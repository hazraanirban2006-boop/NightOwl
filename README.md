
# NightOwl

**Autonomous Code Quality Engineer**

NightOwl is an open-source project aiming to automate software repository inspection, code-quality analysis, issue prioritization, fix validation, and reporting.

The project is currently under active development.

## Current Features

- FastAPI application with health-check endpoints.
- Read-only Git repository scanner.
- Detection of supported programming languages.
- File count and language statistics.
- Exclusion of common generated and dependency directories.
- File-size and scan-count limits.
- API validation and error handling.

## Technology Stack

| Technology | Purpose |
|---|---|
| Python | Core development |
| FastAPI | REST API |
| Pydantic | Request validation |
| Pytest | Automated testing |
| Omega | Planned agent orchestration |
| Tirion | Planned coding-agent integration |
| SonarQube Cloud | Planned code-quality analysis |
| Ollama | Local AI model backend |

## Project Structure

    NightOwl/
    ├── src/
    │   ├── main.py
    │   └── quality/
    │       └── scanner.py
    ├── tests/
    │   └── test_scanner.py
    ├── docs/
    ├── logs/
    ├── requirements.txt
    ├── .gitignore
    ├── LICENSE
    └── README.md

## Getting Started

### Requirements

- Python 3.12+
- Git

### Installation

Clone the repository:

    git clone <YOUR_PUBLIC_REPOSITORY_URL>
    cd NightOwl

Create a virtual environment:

    python -m venv .venv

Activate it on Windows PowerShell:

    .\.venv\Scripts\Activate.ps1

Install dependencies:

    python -m pip install -r requirements.txt

### Run the API

    python -m uvicorn src.main:app --reload

The API runs locally at:

    http://127.0.0.1:8000

Interactive API documentation:

    http://127.0.0.1:8000/docs

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| GET | `/` | Project information |
| GET | `/health` | API health check |
| POST | `/scan` | Scan a local Git repository |

### Scan a Repository

Example request:

    {
      "repository_path": "C:\\path\\to\\your\\git-repository"
    }

The scanner returns repository metadata, supported file information, language counts, and scan status.

Scanning is read-only. No source files are modified.

## Run Tests

    python -m pytest -v

## Current Limitations

- Static code-quality analysis is not yet implemented.
- SonarQube Cloud integration is pending.
- Omega autonomous agent orchestration is pending.
- Tirion coding-agent integration is pending.
- Automated code fixes and validation are pending.
- Long-running unattended execution and recovery are pending.

## Security

- Never commit API keys, access tokens, passwords, or other secrets.
- Keep local environment files out of version control.
- The API is intended for local development and should not be exposed publicly without appropriate security controls.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).
