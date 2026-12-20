from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core.models import Role

User = get_user_model()

DEMO_USERS = [
    {"username": "admin", "email": "admin@eems.local", "first_name": "System",
     "last_name": "Admin", "role": Role.ADMIN, "is_staff": True, "is_superuser": True},
    {"username": "hr", "email": "hr@eems.local", "first_name": "Priya",
     "last_name": "Sharma", "role": Role.HR, "is_staff": True},
    {"username": "manager", "email": "manager@eems.local", "first_name": "Rahul",
     "last_name": "Verma", "role": Role.MANAGER},
    {"username": "employee", "email": "employee@eems.local", "first_name": "Amit",
     "last_name": "Patil", "role": Role.EMPLOYEE},
]


class Command(BaseCommand):
    help = "Create one demo user per role for local development."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="Demo@12345",
                            help="Password for all demo users.")

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_demo_data only runs when DEBUG=True.")

        for data in DEMO_USERS:
            username = data["username"]
            defaults = {k: v for k, v in data.items() if k != "username"}
            user, created = User.objects.get_or_create(username=username, defaults=defaults)

            if created:
                user.set_password(options["password"])
                user.save(update_fields=["password"])
                self.stdout.write(self.style.SUCCESS(f"Created {data['role']}: {username}"))
            else:
                self.stdout.write(f"Skipped (already exists): {username}")

        # TODO: seed departments and employees here once those models exist.

        self.stdout.write(self.style.SUCCESS("Demo data ready."))