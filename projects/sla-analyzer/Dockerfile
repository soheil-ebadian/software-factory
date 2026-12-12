FROM python:3.12-slim

WORKDIR /app

# Create non-root user for production container security
RUN useradd --create-home appuser

COPY pyproject.toml README.md ./
COPY src ./src

ENV PYTHONPATH=/app/src
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

USER appuser

ENTRYPOINT ["python", "-m", "sla_analyzer.cli"]
CMD ["--help"]
