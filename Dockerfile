# Build for linux/amd64 — AgentBox runs amd64 (arm64-only images are the classic trap).
FROM --platform=linux/amd64 python:3.11-slim

WORKDIR /app

# Install dependencies first for better layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code
COPY app.py .

# AgentBox default Internal Port
EXPOSE 8080

# Self-starting: no manual steps, listens on 0.0.0.0:8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
