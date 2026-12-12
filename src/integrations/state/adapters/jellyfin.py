"""Jellyfin's half of watched-state synchronization.

Jellyfin is the reference adapter because its write is a *set* rather than an
increment (``POST``/``DELETE /Users/{uid}/PlayedItems/{id}``), so re-issuing one
cannot manufacture a second play. That is what makes retry-by-read-first safe
here, and it is why Jellyfin is the only provider shipping with an enabled
write direction.
"""

import logging

from app.models import Item, ItemProviderLink, MediaTypes, Sources
from integrations.jellyfin_client import (
    JellyfinAuthError,
    JellyfinClient,
    JellyfinClientError,
    normalize_jellyfin_guid,
)
from integrations.models import (
    CAPABILITY_WATCHED_PUSH_PLAYED,
    CAPABILITY_WATCHED_PUSH_UNPLAYED,
    CAPABILITY_WATCHED_READ,
    CAPABILITY_WATCHED_WRITE_PLAYED,
    CAPABILITY_WATCHED_WRITE_UNPLAYED,
    OutboundDeliveryStatus,
    SyncBinding,
    SyncClientKind,
)
from integrations.state.adapters.base import (
    RemoteState,
    TerminalAdapterError,
    TransientAdapterError,
)

logger = logging.getLogger(__name__)

# Floppy source -> Jellyfin provider id key.
_PROVIDER_BY_SOURCE = {
    Sources.TMDB.value: "Tmdb",
    Sources.TVDB.value: "Tvdb",
    Sources.IMDB.value: "Imdb",
}
_EXT_ID_KEY_TO_PROVIDER = (
    ("tmdb_id", "Tmdb"),
    ("tvdb_id", "Tvdb"),
    ("imdb_id", "Imdb"),
)

_SUPPORTED_MEDIA_TYPES = frozenset(
    {MediaTypes.MOVIE.value, MediaTypes.EPISODE.value},
)


def _provider_candidates_for_item(item) -> list[tuple[str, str]]:
    """Return ordered (Jellyfin provider, id) pairs for a Floppy movie or episode."""
    candidates: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(provider: str | None, value) -> None:
        if not provider or value is None:
            return
        text = str(value).strip()
        if not text:
            return
        key = (provider, text)
        if key not in seen:
            seen.add(key)
            candidates.append(key)

    add(_PROVIDER_BY_SOURCE.get(item.source), item.media_id)

    link_item = item
    link_media_type = MediaTypes.MOVIE.value
    if item.media_type == MediaTypes.EPISODE.value:
        link_media_type = MediaTypes.TV.value
        link_item = (
            Item.objects.filter(
                media_id=item.media_id,
                source=item.source,
                media_type=MediaTypes.TV.value,
            )
            .order_by("id")
            .first()
        )

    if link_item is not None:
        ext_ids = getattr(link_item, "provider_external_ids", None) or {}
        if isinstance(ext_ids, dict):
            for ext_key, provider in _EXT_ID_KEY_TO_PROVIDER:
                add(provider, ext_ids.get(ext_key))
        for provider_slug, provider_media_id in ItemProviderLink.objects.filter(
            item=link_item,
            provider_media_type=link_media_type,
            provider__in=_PROVIDER_BY_SOURCE,
        ).values_list("provider", "provider_media_id"):
            add(_PROVIDER_BY_SOURCE.get(provider_slug), provider_media_id)

    return candidates


class JellyfinStateAdapter:
    """Read and write Jellyfin watched state for one binding."""

    CAPABILITIES = frozenset(
        {
            CAPABILITY_WATCHED_READ,
            CAPABILITY_WATCHED_WRITE_PLAYED,
            CAPABILITY_WATCHED_WRITE_UNPLAYED,
            CAPABILITY_WATCHED_PUSH_PLAYED,
            CAPABILITY_WATCHED_PUSH_UNPLAYED,
        },
    )

    def __init__(self, account):
        """Bind the adapter to one Jellyfin account."""
        self.account = account
        self._client = None

    @property
    def client(self):
        """Return a lazily built Jellyfin client."""
        if self._client is None:
            from integrations.imports.helpers import decrypt_or_raise

            self._client = JellyfinClient(
                base_url=self.account.base_url,
                api_key=decrypt_or_raise(self.account.api_key),
                user_id=self.account.jellyfin_user_id,
            )
        return self._client

    def resolve_external_id(self, item):
        """Return the Jellyfin item id for a Floppy item, or None."""
        # The server's numbering is independent of the personal tracking
        # order. Without an explicit reverse mapping this must need review.
        if getattr(item, "episode_order_id", None):
            return None

        if item.media_type not in _SUPPORTED_MEDIA_TYPES:
            return None

        candidates = _provider_candidates_for_item(item)
        if not candidates:
            return None

        if item.media_type == MediaTypes.EPISODE.value:
            if item.season_number is None or item.episode_number is None:
                return None
            return self._resolve_episode_id(
                candidates,
                item.season_number,
                item.episode_number,
            )

        for provider, provider_id in candidates:
            try:
                found = self.client.find_item_by_provider_id(
                    provider,
                    provider_id,
                    include_item_types="Movie",
                )
            except JellyfinAuthError as error:
                raise TerminalAdapterError(str(error)) from error
            except JellyfinClientError as error:
                raise TransientAdapterError(str(error)) from error
            if found is not None and found.get("Id"):
                return found.get("Id")
        return None

    def _resolve_episode_id(self, candidates, season_number, episode_number):
        """Resolve an episode via its parent Series item and season/episode numbers.

        Jellyfin episodes carry episode-level provider IDs rather than the
        series-level ID stored on Floppy episode items, so look up the unique
        parent Series first and then locate the episode within that season.
        """
        for provider, provider_id in candidates:
            try:
                series = self.client.find_item_by_provider_id(
                    provider,
                    provider_id,
                    include_item_types="Series",
                )
                if series is None or not series.get("Id"):
                    continue
                episode = self.client.find_episode_in_series(
                    series["Id"],
                    season_number,
                    episode_number,
                )
            except JellyfinAuthError as error:
                raise TerminalAdapterError(str(error)) from error
            except JellyfinClientError as error:
                raise TransientAdapterError(str(error)) from error
            if episode is not None and episode.get("Id"):
                return episode.get("Id")
        return None

    def read_state(self, external_id):
        """Return Jellyfin's current state for one item, or None if unknown."""
        try:
            user_data = self.client.get_item_user_data(external_id)
        except JellyfinAuthError as error:
            raise TerminalAdapterError(str(error)) from error
        except JellyfinClientError as error:
            raise TransientAdapterError(str(error)) from error

        if not user_data:
            return None

        return RemoteState(
            watched=bool(user_data.get("Played")),
            play_count=int(user_data.get("PlayCount") or 0),
            watched_at=user_data.get("LastPlayedDate"),
        )

    def write_watched(self, external_id, *, watched):
        """Set Jellyfin's played flag for one item."""
        try:
            if watched:
                self.client.mark_played(external_id)
            else:
                self.client.mark_unplayed(external_id)
        except JellyfinAuthError as error:
            raise TerminalAdapterError(str(error)) from error
        except JellyfinClientError as error:
            raise TransientAdapterError(str(error)) from error


def _find_binding_for_account(
    bindings,
    server_id: str,
    jellyfin_user_id: str,
    *,
    total_accounts: int,
):
    """Return the existing SyncBinding matching one Jellyfin connection, or None."""
    norm_server = normalize_jellyfin_guid(server_id)
    norm_profile = normalize_jellyfin_guid(jellyfin_user_id)

    if norm_server:
        for binding in bindings:
            if normalize_jellyfin_guid(binding.instance_key) != norm_server:
                continue
            if not binding.profile_key or normalize_jellyfin_guid(binding.profile_key) == norm_profile:
                return binding
        for binding in bindings:
            if binding.instance_key:
                continue
            if normalize_jellyfin_guid(binding.profile_key) == norm_profile or (
                not binding.profile_key and total_accounts <= 1
            ):
                return binding
        return None

    for binding in bindings:
        if norm_profile and normalize_jellyfin_guid(binding.profile_key) == norm_profile:
            return binding
    if total_accounts <= 1 and len(bindings) == 1:
        return bindings[0]
    return None


def _retire_binding(binding) -> None:
    """Deactivate and delete a replaced or disconnected Jellyfin binding."""
    from integrations.state import identity

    identity.deactivate_binding(binding)
    binding.deliveries.filter(
        status=OutboundDeliveryStatus.PENDING.value,
    ).update(status=OutboundDeliveryStatus.SKIPPED.value)
    binding.delete()


def ensure_jellyfin_binding(
    user,
    account,
    *,
    previous_server_id: str | None = None,
    previous_user_id: str | None = None,
):
    """Ensure a Jellyfin connection has a matching SyncBinding.

    New bindings start pending with no approved capabilities or directions, so
    this never broadens permissions silently. When a connection is edited to
    point at a different server or Jellyfin user, the old binding is retired so
    approvals never carry over to a different profile.
    """
    from integrations.state import identity

    if account is None or not account.base_url or not account.api_key:
        return None

    bindings = list(
        SyncBinding.objects.filter(
            user=user,
            client_kind=SyncClientKind.JELLYFIN.value,
        ).order_by("id"),
    )
    total_accounts = user.jellyfin_accounts.count()

    if previous_server_id is not None or previous_user_id is not None:
        server_changed = bool(
            previous_server_id
            and account.server_id
            and normalize_jellyfin_guid(previous_server_id)
            != normalize_jellyfin_guid(account.server_id)
        )
        profile_changed = bool(
            previous_user_id
            and account.jellyfin_user_id
            and normalize_jellyfin_guid(previous_user_id)
            != normalize_jellyfin_guid(account.jellyfin_user_id)
        )
        if server_changed or profile_changed:
            old_binding = _find_binding_for_account(
                bindings,
                previous_server_id or "",
                previous_user_id or "",
                total_accounts=total_accounts,
            )
            if old_binding is not None:
                _retire_binding(old_binding)
                bindings = [b for b in bindings if b.pk != old_binding.pk]

    binding = _find_binding_for_account(
        bindings,
        account.server_id,
        account.jellyfin_user_id,
        total_accounts=total_accounts,
    )
    if binding is not None:
        if not binding.instance_key and account.server_id:
            collision = SyncBinding.objects.filter(
                user=user,
                client_kind=SyncClientKind.JELLYFIN.value,
                instance_key=account.server_id,
                profile_key=binding.profile_key,
            ).exclude(pk=binding.pk).exists()
            if not collision:
                binding = identity.narrow_instance_key(binding, account.server_id)
        if account.display_name and binding.label != account.display_name:
            binding.label = account.display_name
            binding.save(update_fields=["label", "updated_at"])
        return binding

    binding, _ = identity.get_or_create_binding(
        user,
        SyncClientKind.JELLYFIN.value,
        instance_key=account.server_id,
        profile_key=account.jellyfin_user_id,
        label=account.display_name,
    )
    return binding


def ensure_jellyfin_bindings(user) -> None:
    """Create missing pending SyncBindings for any connected Jellyfin accounts."""
    from integrations.state import identity

    accounts = list(user.jellyfin_accounts.order_by("id"))
    if not accounts:
        return

    bindings = list(
        SyncBinding.objects.filter(
            user=user,
            client_kind=SyncClientKind.JELLYFIN.value,
        ).order_by("id"),
    )
    total_accounts = len(accounts)
    for account in accounts:
        if not account.base_url or not account.api_key:
            continue
        existing = _find_binding_for_account(
            bindings,
            account.server_id,
            account.jellyfin_user_id,
            total_accounts=total_accounts,
        )
        if existing is not None:
            continue
        binding, _ = identity.get_or_create_binding(
            user,
            SyncClientKind.JELLYFIN.value,
            instance_key=account.server_id,
            profile_key=account.jellyfin_user_id,
            label=account.display_name,
        )
        bindings.append(binding)


def remove_jellyfin_binding(user, account) -> None:
    """Deactivate and remove the SyncBinding owned by a disconnected account."""
    bindings = list(
        SyncBinding.objects.filter(
            user=user,
            client_kind=SyncClientKind.JELLYFIN.value,
        ).order_by("id"),
    )
    if not bindings:
        return
    binding = _find_binding_for_account(
        bindings,
        account.server_id,
        account.jellyfin_user_id,
        total_accounts=user.jellyfin_accounts.count(),
    )
    if binding is not None:
        _retire_binding(binding)


def build_adapter(binding):
    """Return the adapter for a Jellyfin binding, or None when unusable."""
    from integrations.models import JellyfinAccount

    # A binding names one server and profile; resolve exactly that connection so
    # an approved push can never land on another of the user's servers. A
    # connection that never learned its server id (saved before ids were
    # stored) can only be matched when it is the user's single connection.
    accounts = list(JellyfinAccount.objects.filter(user=binding.user))
    norm_instance = normalize_jellyfin_guid(binding.instance_key)
    norm_profile = normalize_jellyfin_guid(binding.profile_key)
    matches = [
        row
        for row in accounts
        if norm_instance
        and normalize_jellyfin_guid(row.server_id) == norm_instance
        and (
            not norm_profile
            or normalize_jellyfin_guid(row.jellyfin_user_id) == norm_profile
        )
    ]
    if len(matches) == 1:
        account = matches[0]
    else:
        account = accounts[0] if len(accounts) == 1 else None
    if account is None or not account.base_url or not account.api_key:
        return None
    return JellyfinStateAdapter(account)
