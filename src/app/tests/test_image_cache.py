import json
import os
import tempfile
import time
from io import BytesIO
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.request import Request

from api.renderers import ImageCacheJSONRenderer
from app import image_cache


def _png_bytes():
    output = BytesIO()
    Image.new("RGB", (2, 2), "red").save(output, format="PNG")
    return output.getvalue()


def _response(body, *, content_type="image/png", status_code=200, **headers):
    response = Mock()
    response.status_code = status_code
    response.headers = {"Content-Type": content_type, **headers}
    response.is_redirect = status_code in {301, 302, 303, 307, 308}
    response.is_permanent_redirect = status_code in {301, 308}
    response.iter_content.side_effect = lambda chunk_size: [body]
    response.close = Mock()
    return response


class ImageCacheServiceTests(TestCase):
    """Exercise URL policy, disk storage, endpoint headers, and cleanup."""

    def setUp(self):
        self.data_dir = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(FLOPPY_DATA_DIR=self.data_dir.name)
        self.settings_override.enable()
        cache.delete(image_cache.SETTING_CACHE_KEY)
        image_cache.set_enabled(False)

    def tearDown(self):
        image_cache.invalidate_setting_cache()
        self.settings_override.disable()
        self.data_dir.cleanup()

    def test_approved_urls_rewrite_but_manual_and_local_urls_do_not(self):
        image_cache.set_enabled(True)
        request = RequestFactory().get("/api/v1/info/")
        approved = "https://image.tmdb.org/t/p/w500/poster.jpg?x=1"

        rewritten = image_cache.rewrite_image_url(approved, request=request)

        self.assertTrue(rewritten.startswith("http://testserver/image-cache/"))
        self.assertNotEqual(rewritten, approved)
        for value in (
            "",
            "data:image/png;base64,abc",
            "/static/img/placeholder.png",
            "https://example.com/manual.jpg",
            "http://127.0.0.1:8080/image.jpg",
            "http://audiobookshelf.local/image.jpg",
        ):
            self.assertEqual(image_cache.rewrite_image_url(value, request), value)

    def test_anonymous_miss_fetches_once_then_hit_returns_cache_headers(self):
        image_cache.set_enabled(True)
        source_url = "https://image.tmdb.org/t/p/original/poster.jpg"
        token = image_cache._token_for_url(source_url)
        body = _png_bytes()
        response = _response(body, **{"Content-Length": str(len(body))})

        with patch("app.image_cache.requests.get", return_value=response) as fetch:
            first = self.client.get(reverse("image_cache", kwargs={"token": token}))
            second = self.client.get(
                reverse("image_cache", kwargs={"token": token}),
                HTTP_IF_NONE_MATCH=first["ETag"],
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first["Content-Type"], "image/png")
        self.assertEqual(first["Content-Length"], str(len(body)))
        self.assertEqual(
            first["Cache-Control"],
            f"public, max-age={image_cache.CACHE_MAX_AGE_SECONDS}, immutable",
        )
        self.assertEqual(b"".join(first.streaming_content), body)
        self.assertEqual(second.status_code, 304)
        fetch.assert_called_once()
        self.assertEqual(image_cache.cache_stats()["count"], 1)

    def test_disabled_cache_serves_existing_files_but_does_not_download(self):
        source_url = "https://image.tmdb.org/t/p/original/poster.jpg"
        token = image_cache._token_for_url(source_url)
        body = _png_bytes()
        image_cache.set_enabled(True)
        with patch(
            "app.image_cache.requests.get",
            return_value=_response(body, **{"Content-Length": str(len(body))}),
        ):
            self.assertEqual(
                self.client.get(reverse("image_cache", kwargs={"token": token})).status_code,
                200,
            )

        image_cache.set_enabled(False)
        with patch("app.image_cache.requests.get") as fetch:
            self.assertEqual(
                self.client.get(reverse("image_cache", kwargs={"token": token})).status_code,
                200,
            )
            missing_token = image_cache._token_for_url(
                "https://image.tmdb.org/t/p/original/missing.jpg",
            )
            self.assertEqual(
                self.client.get(
                    reverse("image_cache", kwargs={"token": missing_token}),
                ).status_code,
                404,
            )
        fetch.assert_not_called()

    def test_tampering_unknown_hosts_redirects_and_non_images_are_rejected(self):
        image_cache.set_enabled(True)
        valid_token = image_cache._token_for_url(
            "https://image.tmdb.org/t/p/original/valid.jpg",
        )
        tampered_token = f"{valid_token[:-1]}x"
        self.assertEqual(
            self.client.get(reverse("image_cache", kwargs={"token": tampered_token})).status_code,
            404,
        )
        unknown_token = image_cache._token_for_url("https://example.com/image.jpg")
        self.assertEqual(
            self.client.get(reverse("image_cache", kwargs={"token": unknown_token})).status_code,
            404,
        )

        source_url = "https://image.tmdb.org/t/p/original/unsafe.jpg"
        token = image_cache._token_for_url(source_url)
        redirect = _response(
            b"",
            status_code=302,
            **{"Location": "http://127.0.0.1/private", "Content-Type": "text/plain"},
        )
        with patch("app.image_cache.requests.get", return_value=redirect) as fetch:
            self.assertEqual(
                self.client.get(reverse("image_cache", kwargs={"token": token})).status_code,
                404,
            )
        fetch.assert_called_once()

        non_image = _response(b"not an image", content_type="text/html")
        with patch("app.image_cache.requests.get", return_value=non_image):
            self.assertEqual(
                self.client.get(reverse("image_cache", kwargs={"token": token})).status_code,
                404,
            )

    def test_cleanup_removes_old_entries_and_preserves_recent_entries(self):
        image_cache.set_enabled(True)
        body = _png_bytes()
        urls = [
            "https://image.tmdb.org/t/p/original/old.jpg",
            "https://image.tmdb.org/t/p/original/recent.jpg",
        ]
        with patch(
            "app.image_cache.requests.get",
            side_effect=[
                _response(body, **{"Content-Length": str(len(body))}),
                _response(body, **{"Content-Length": str(len(body))}),
            ],
        ):
            for url in urls:
                self.client.get(
                    reverse(
                        "image_cache",
                        kwargs={"token": image_cache._token_for_url(url)},
                    ),
                )

        old_data, old_metadata = image_cache._paths(urls[0])
        old_time = time.time() - image_cache.CACHE_STALE_AFTER_SECONDS - 1
        os.utime(old_data, (old_time, old_time))
        os.utime(old_metadata, (old_time, old_time))

        summary = image_cache.cleanup_stale_images()

        self.assertEqual(summary["removed_count"], 1)
        self.assertGreater(summary["removed_bytes"], 0)
        self.assertFalse(old_data.exists())
        self.assertTrue(image_cache._paths(urls[1])[0].exists())

    def test_api_renderer_rewrites_image_fields_without_changing_shape(self):
        image_cache.set_enabled(True)
        request = Request(RequestFactory().get("/api/v1/info/"))
        payload = {
            "image": "https://image.tmdb.org/t/p/w500/poster.jpg",
            "nested": [{"image_url": "https://example.com/manual.jpg"}],
        }

        rendered = ImageCacheJSONRenderer().render(
            payload,
            renderer_context={"request": request},
        )
        result = json.loads(rendered)

        self.assertTrue(result["image"].startswith("http://testserver/image-cache/"))
        self.assertEqual(result["nested"][0]["image_url"], "https://example.com/manual.jpg")
        self.assertEqual(set(result), set(payload))

    def test_nginx_accel_offloads_cached_image_via_internal_redirect(self):
        image_cache.set_enabled(True)
        source_url = "https://image.tmdb.org/t/p/original/accel.jpg"
        token = image_cache._token_for_url(source_url)
        body = _png_bytes()
        with patch(
            "app.image_cache.requests.get",
            return_value=_response(body, **{"Content-Length": str(len(body))}),
        ):
            with override_settings(FLOPPY_NGINX_ACCEL=True):
                response = self.client.get(reverse("image_cache", kwargs={"token": token}))
                not_modified = self.client.get(
                    reverse("image_cache", kwargs={"token": token}),
                    HTTP_IF_NONE_MATCH=response["ETag"],
                )

        data_path, _metadata_path = image_cache._paths(source_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(
            response["X-Accel-Redirect"],
            f"/_internal/image-cache/{data_path.name}",
        )
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertIn(response.get("Content-Length"), (None, "0"))
        self.assertEqual(
            response["Cache-Control"],
            f"public, max-age={image_cache.CACHE_MAX_AGE_SECONDS}, immutable",
        )
        self.assertEqual(not_modified.status_code, 304)

    def test_large_png_is_optimized_to_webp_and_animated_gif_is_preserved(self):
        image_cache.set_enabled(True)
        png_url = "https://images.igdb.com/igdb/image/upload/t_cover_big_2x/large.png"
        # Gradient/noise image exceeds MIN_OPTIMIZE_BYTES as PNG and compresses smaller in WebP.
        gradient = Image.effect_noise((1600, 2400), 12).convert("RGB")
        png_buf = BytesIO()
        gradient.save(png_buf, format="PNG")
        png_body = png_buf.getvalue()
        self.assertGreater(len(png_body), image_cache.MIN_OPTIMIZE_BYTES)

        with patch(
            "app.image_cache.requests.get",
            return_value=_response(
                png_body,
                content_type="image/png",
                **{"Content-Length": str(len(png_body))},
            ),
        ):
            png_resp = self.client.get(
                reverse("image_cache", kwargs={"token": image_cache._token_for_url(png_url)}),
            )

        self.assertEqual(png_resp.status_code, 200)
        self.assertEqual(png_resp["Content-Type"], "image/webp")
        saved_bytes = b"".join(png_resp.streaming_content)
        self.assertLess(len(saved_bytes), len(png_body))
        with Image.open(BytesIO(saved_bytes)) as saved_img:
            self.assertEqual(saved_img.format, "WEBP")
            self.assertLessEqual(max(saved_img.size), image_cache.MAX_OPTIMIZED_EDGE_PIXELS)

        gif_url = "https://images.igdb.com/igdb/image/upload/t_cover_big_2x/anim.gif"
        frames = [Image.new("RGB", (64, 64), color) for color in ("red", "blue")]
        gif_buf = BytesIO()
        frames[0].save(gif_buf, format="GIF", save_all=True, append_images=frames[1:])
        gif_body = gif_buf.getvalue()
        with patch(
            "app.image_cache.requests.get",
            return_value=_response(
                gif_body,
                content_type="image/gif",
                **{"Content-Length": str(len(gif_body))},
            ),
        ):
            gif_resp = self.client.get(
                reverse("image_cache", kwargs={"token": image_cache._token_for_url(gif_url)}),
            )
        self.assertEqual(gif_resp["Content-Type"], "image/gif")
        self.assertEqual(b"".join(gif_resp.streaming_content), gif_body)

    def test_touch_is_throttled_until_interval_elapses(self):
        image_cache.set_enabled(True)
        url = "https://image.tmdb.org/t/p/original/touch.jpg"
        token = image_cache._token_for_url(url)
        body = _png_bytes()
        with patch(
            "app.image_cache.requests.get",
            return_value=_response(body, **{"Content-Length": str(len(body))}),
        ):
            self.client.get(reverse("image_cache", kwargs={"token": token}))

        data_path, metadata_path = image_cache._paths(url)
        recent_mtime = time.time() - 60
        os.utime(data_path, (recent_mtime, recent_mtime))
        os.utime(metadata_path, (recent_mtime, recent_mtime))
        self.client.get(reverse("image_cache", kwargs={"token": token}))
        self.assertAlmostEqual(data_path.stat().st_mtime, recent_mtime, delta=2)

        old_mtime = time.time() - image_cache.TOUCH_INTERVAL_SECONDS - 60
        os.utime(data_path, (old_mtime, old_mtime))
        os.utime(metadata_path, (old_mtime, old_mtime))
        self.client.get(reverse("image_cache", kwargs={"token": token}))
        self.assertGreater(data_path.stat().st_mtime, old_mtime + 100)

    def test_enforce_size_limit_evicts_oldest_entries_down_to_target(self):
        image_cache.set_enabled(True)
        body = _png_bytes()
        urls = [
            "https://image.tmdb.org/t/p/original/one.jpg",
            "https://image.tmdb.org/t/p/original/two.jpg",
            "https://image.tmdb.org/t/p/original/three.jpg",
        ]
        with patch(
            "app.image_cache.requests.get",
            side_effect=[
                _response(body, **{"Content-Length": str(len(body))}),
                _response(body, **{"Content-Length": str(len(body))}),
                _response(body, **{"Content-Length": str(len(body))}),
            ],
        ):
            for url in urls:
                self.client.get(
                    reverse("image_cache", kwargs={"token": image_cache._token_for_url(url)}),
                )

        now = time.time()
        entry_sizes = []
        for idx, url in enumerate(urls):
            data_path, metadata_path = image_cache._paths(url)
            ts = now - (len(urls) - idx) * 100
            os.utime(data_path, (ts, ts))
            os.utime(metadata_path, (ts, ts))
            entry_sizes.append(data_path.stat().st_size + metadata_path.stat().st_size)

        cap_bytes = sum(entry_sizes[1:]) + 10
        with override_settings(FLOPPY_IMAGE_CACHE_MAX_BYTES=cap_bytes):
            summary = image_cache.cleanup_stale_images()

        self.assertGreaterEqual(summary["removed_count"], 1)
        self.assertFalse(image_cache._paths(urls[0])[0].exists())
        self.assertTrue(image_cache._paths(urls[2])[0].exists())
        self.assertLessEqual(
            image_cache.cache_stats()["bytes"],
            int(cap_bytes * image_cache.EVICTION_TARGET_RATIO),
        )
