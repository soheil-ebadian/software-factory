FROM python:3.12-slim

WORKDIR /app
RUN useradd --create-home appuser

COPY pyproject.toml README.md ./
COPY src ./src

ENV PYTHONPATH=/app/src
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

USER appuser
CMD ["python", "-m", "{{PACKAGE_NAME}}.main"]
