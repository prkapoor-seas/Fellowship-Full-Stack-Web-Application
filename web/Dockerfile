# Main application service (Flask + Jinja templates).
# Build context is this directory (web/).
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Keep the application as an importable package while retaining the database
# and seed-file paths rooted at /app.
COPY schema.sql mock.sql ./
COPY . ./web

EXPOSE 8080
CMD ["gunicorn", "--workers", "2", "--bind", "0.0.0.0:8080", "web:create_app()"]
