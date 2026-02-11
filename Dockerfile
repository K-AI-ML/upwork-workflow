FROM python:3.12-slim

WORKDIR /app

# Copy everything first
COPY . .

# Install the package
RUN pip install --no-cache-dir .

# Run as non-root
RUN useradd -m appuser
USER appuser

CMD ["python", "-m", "app.main"]
