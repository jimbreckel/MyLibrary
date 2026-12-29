FROM python:3.13-slim

# Enable .pyc bytecode caching so large catalog modules load in <0.5s on worker restart
ENV PYTHONDONTWRITEBYTECODE=0
ENV PYTHONUNBUFFERED=1

# Set working directory
WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install python dependencies
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt

# Copy project files
COPY . /app/
RUN python -m compileall -q /app/catalog /app/core || true

# Expose port
EXPOSE 8000

# Start command
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "core.wsgi:application"]
