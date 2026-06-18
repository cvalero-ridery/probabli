FROM python:3.11-slim

WORKDIR /app

# System dependencies for psycopg2
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Create data directories (overridden by volume mounts in production)
RUN mkdir -p /app/data/raw /app/data/cache /app/data/db

# Default: run the API server
# To run the pipeline: docker run ... python -m application.run_pipeline
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
