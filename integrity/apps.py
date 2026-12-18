from django.apps import AppConfig


class IntegrityConfig(AppConfig):
    name = 'integrity'

    def ready(self):
        import integrity.checks  # noqa: F401
