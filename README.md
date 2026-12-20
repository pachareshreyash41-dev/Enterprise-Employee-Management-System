# Enterprise Employee Management System

## 1. Project Title

**Enterprise Employee Management System (EEMS)**

## 2. Description

An enterprise-level Employee Management System developed using Python and Django to simplify HR operations. It provides centralized management of employees, departments, attendance, leave requests, payroll processing, and HR reports through a structured web application.

## 3. Badges

![Python](https://img.shields.io/badge/Python-3.11-blue?logo=python)
![Django](https://img.shields.io/badge/Django-Framework-092E20?logo=django)
![SQLite](https://img.shields.io/badge/Database-SQLite-003B57?logo=sqlite)
![HTML](https://img.shields.io/badge/HTML-5-E34F26?logo=html5)
![CSS](https://img.shields.io/badge/CSS-3-1572B6?logo=css3)
![JavaScript](https://img.shields.io/badge/JavaScript-ES6-F7DF1E?logo=javascript)
![Testing](https://img.shields.io/badge/Testing-Pytest-0A9EDC?logo=pytest)

## 4. Installation

Follow these steps to install and run the project locally.

### Prerequisites

- Python 3.11
- Git
- Visual Studio Code (recommended)

### Step 1: Clone the repository

```bash
git clone https://github.com/pachareshreyash41-dev
```

### Step 2: Navigate to the project directory

```bash
cd Enterprise-Employee-Management-System
```

### Step 3: Create a virtual environment

```bash
py -3.11 -m venv .venv
```

### Step 4: Activate virtual environment

**Windows CMD:**

```cmd
.venv\Scripts\activate
```

### Step 5: Install dependencies

```bash
python -m pip install --upgrade pip
pip install -r requirements/development.txt
```

### Step 6: Configure environment variables

```cmd
copy .env.example .env
```

Update the required configuration values inside the `.env` file.

### Step 7: Apply database migrations

```bash
python manage.py migrate
```

### Step 8: Create administrator account

```bash
python manage.py createsuperuser
```

### Step 9: Run the development server

```bash
python manage.py runserver
```

The application will be available at:

`http://127.0.0.1:8000/`

## 5. Usage

After starting the development server:

1. Open the application in your web browser.
2. Log in using your registered credentials.
3. Access the dashboard.
4. Manage employee and department records.
5. Track employee attendance.
6. Submit and manage leave requests.
7. Generate monthly payroll and payslips.
8. View HR reports and export data.

**Django Admin Panel:**

`http://127.0.0.1:8000/admin/`

## 6. Features

- **Employee Management:** Create, update, view, and manage employee information.
- **Department Management:** Organize employees into different departments.
- **Attendance Management:** Track employee attendance and working records.
- **Leave Management:** Submit, approve, reject, and manage leave requests.
- **Payroll Management:** Generate monthly payroll records and employee payslips.
- **Authentication:** Secure user login and role-based access control.
- **Reports & Analytics:** Generate employee, attendance, leave, and payroll reports.
- **Data Export:** Export reports in CSV, Excel, and PDF formats.
- **Admin Dashboard:** Centralized management of HR operations.
- **Automated Testing:** Application testing using Pytest.

## 7. Configuration

The application uses environment variables for managing project settings.

Create your `.env` file from `.env.example`:

```env
SECRET_KEY=your-secret-key
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1

DATABASE_URL=sqlite:///db.sqlite3
```

### Configuration Notes

- `SECRET_KEY`: Django security key.
- `DEBUG`: Enables development debugging.
- `ALLOWED_HOSTS`: Defines permitted application hosts.
- `DATABASE_URL`: Database connection configuration.

**Important:** Never upload your `.env` file or secret credentials to GitHub.

For production deployment, use secure environment variables and appropriate production settings.

## 8. Contributing

Contributions are welcome!

To contribute:

1. Fork this repository.
2. Create a new feature branch.

```bash
git checkout -b feature/your-feature-name
```

3. Make your changes.
4. Run the automated tests.

```bash
python -m pytest -v
```

5. Commit your changes.

```bash
git commit -m "Add your feature"
```

6. Push your branch.

```bash
git push origin feature/your-feature-name
```

7. Open a Pull Request.

Please ensure your code follows Python best practices and includes appropriate tests.

## 9. Author

**Shreyash Pachare**

- GitHub: [@pachareshreyash41-dev](https://github.com/pachareshreyash41-dev)

## 10. Acknowledgements

- [Python](https://www.python.org/) – Programming language.
- [Django](https://www.djangoproject.com/) – Web development framework.
- [SQLite](https://www.sqlite.org/) – Database management.
- [Pytest](https://pytest.org/) – Automated testing framework.
- [Shields.io](https://shields.io/) – Project badges.

Thanks to the open-source community for providing the tools and resources used in this project.

---

**Developed with Python and Django.**
