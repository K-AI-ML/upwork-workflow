# Dockerfile
FROM python:3.12-slim

WORKDIR /app

# Install dependencies
COPY pyproject.toml .
RUN pip install --no-cache-dir .

# Copy application code
COPY . .

# Run as non-root
RUN useradd -m appuser
USER appuser

CMD ["python", "-m", "app.main"]
