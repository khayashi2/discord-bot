FROM python:3.12-slim

WORKDIR /app

# Install system dependencies. Pango (+ HarfBuzz subsetting) is what WeasyPrint
# renders PDFs with; the Noto fonts cover emoji and CJK display names.
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libpq-dev \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
        fonts-dejavu-core fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji && \
    rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Default command runs the dashboard (for single-service hosts like Cloud Run);
# docker-compose overrides it per service
CMD ["python", "-m", "dashboard.app"]
