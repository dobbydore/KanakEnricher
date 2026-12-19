# syntax=docker/dockerfile:1
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=5055

WORKDIR /app

# Install minimal OS dependencies for SQLite & curl healthchecks
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# Install python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy application files
COPY . .

# Initialize DB if needed
RUN python main.py init-db

EXPOSE 5055

VOLUME ["/app/data"]

CMD ["python", "main.py", "serve", "--host", "0.0.0.0", "--port", "5055"]
