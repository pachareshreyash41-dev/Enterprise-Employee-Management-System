# Enterprise Employee Management System — Build & Run Guide

This guide uses **Windows Command Prompt (cmd)** and the project's existing Django migrations.

## 1. Requirements

- Windows 10/11
- Python 3.11 or newer (Python 3.11 is a safe choice for this project)
- Internet connection for the first dependency installation

Check Python:

```cmd
py --version
```

If `py` is unavailable, use `python` instead of `py` in the commands below.

## 2. Extract the project

Extract `Enterprise-Employee-Management-System-fixed.zip` to a folder, for example:

```text
C:\Projects\Enterprise-Employee-Management-System
```

Open Command Prompt and move into that folder:

```cmd
cd /d C:\Projects\Enterprise-Employee-Management-System
```

Confirm that `manage.py`, `config`, `apps`, and `requirements` are visible:

```cmd
dir
```

## 3. Create and activate a virtual environment

```cmd
py -m venv .venv
.venv\Scripts\activate
```

The prompt should show `(.venv)`. Confirm the interpreter:

```cmd
python --version
where python
```

The first Python path should point inside this project's `.venv` directory.

## 4. Install dependencies

Upgrade pip and install the development dependencies (this includes the base requirements and test tools):

```cmd
python -m pip install --upgrade pip
python -m pip install -r requirements\development.txt
```

If installation fails, check your internet connection and verify that the virtual environment is active.

## 5. Configure environment variables

Create your local `.env` file from the safe example:

```cmd
copy .env.example .env
```

Open `.env` in VS Code or Notepad. For local development, keep `DEBUG=True` and `DATABASE_URL=sqlite:///db.sqlite3`.

Replace `SECRET_KEY` with a private random value. You can generate one with:

```cmd
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Copy the generated value into `.env`. Do not commit or share `.env`. The included `.env.example` is only a template and contains no real credentials.

## 6. Run Django configuration checks

```cmd
python manage.py check
```

Resolve any reported configuration error before continuing.

## 7. Apply database migrations

The project already includes migration files. Apply them with:

```cmd
python manage.py migrate
```

Do not delete existing migration files or the database to fix migration errors without first backing up any data.

## 8. Create an administrator account

```cmd
python manage.py createsuperuser
```

Follow the prompts to enter a username, email address, and password. Password input is intentionally invisible in Command Prompt while typing.

## 9. Start the development server

```cmd
python manage.py runserver
```

Open these URLs in your browser:

- Application: http://127.0.0.1:8000/
- Django Admin: http://127.0.0.1:8000/admin/

Sign in with the superuser account created in step 8.

Stop the server with `Ctrl+C` in Command Prompt.

## 10. Run the automated tests

With the virtual environment active:

```cmd
python -m pytest
```

For a coverage report:

```cmd
python -m pytest --cov=apps --cov-report=term-missing
```

The test settings use an in-memory SQLite database. Tests do not use your normal development database.

## 11. Optional: collect static files

For deployment preparation (not normally needed for `runserver`):

```cmd
python manage.py collectstatic --noinput
```

## 12. Production deployment notes

Do not use the development server for production. Install `requirements/production.txt`, set `DJANGO_SETTINGS_MODULE=config.settings.production`, configure a production-grade `SECRET_KEY`, `DEBUG=False`, `ALLOWED_HOSTS`, `DATABASE_URL`, email settings, HTTPS and `CSRF_TRUSTED_ORIGINS`. Configure PostgreSQL and a production WSGI server such as Gunicorn. Review Django's deployment checklist before publishing.

## Common commands

```cmd
python manage.py check
python manage.py showmigrations
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
python -m pytest
```
