from django.test import SimpleTestCase

from config.celery import app
from integrations import tasks


class GoodreadsTaskRegistrationTests(SimpleTestCase):
    """Tests for Goodreads Celery task registration."""

    def test_goodreads_task_registers_canonical_and_legacy_names(self):
        """Workers should accept both canonical and legacy Goodreads task names."""
        self.assertEqual(tasks.import_goodreads.name, tasks.GOODREADS_IMPORT_TASK_NAME)
        self.assertEqual(
            app.tasks[tasks.GOODREADS_IMPORT_TASK_NAME].name,
            tasks.GOODREADS_IMPORT_TASK_NAME,
        )

        for task_name in tasks.LEGACY_GOODREADS_IMPORT_TASK_NAMES:
            self.assertIn(task_name, app.tasks)


class PSNTaskRegistrationTests(SimpleTestCase):
    """Tests for PSN Celery task registration."""

    def test_psn_task_pair_registers_by_name(self):
        """Workers and beat schedules address the PSN tasks by these names."""
        self.assertEqual(tasks.import_psn.name, "Import from PSN")
        self.assertEqual(tasks.import_psn_recurring.name, "Import from PSN (Recurring)")
        self.assertIn("Import from PSN", app.tasks)
        self.assertIn("Import from PSN (Recurring)", app.tasks)


class NintendoTaskRegistrationTests(SimpleTestCase):
    """Tests for Nintendo Switch Celery task registration."""

    def test_nintendo_task_pair_registers_by_name(self):
        """Workers and beat schedules address Nintendo tasks by these names."""
        self.assertEqual(tasks.import_nintendo.name, "Import from Nintendo Switch")
        self.assertEqual(
            tasks.import_nintendo_recurring.name,
            "Import from Nintendo Switch (Recurring)",
        )
        self.assertIn("Import from Nintendo Switch", app.tasks)
        self.assertIn("Import from Nintendo Switch (Recurring)", app.tasks)
