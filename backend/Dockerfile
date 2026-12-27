FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY backend/pyproject.toml backend/README.md ./
COPY backend/app ./app
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
# Browser adapters resolve their existing Skill implementations from the
# project-level tools directory.  Keeping it in the image makes the runtime
# boundary explicit; live browser execution still requires a reachable
# BitBrowser instance and is disabled by default.
COPY tools ./tools
RUN pip install --no-cache-dir .

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
