# Use official Python image
FROM python:3.10-slim

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# Set working directory inside container
WORKDIR /app

# Copy only the web service code and its requirements
COPY services/web/ /app/

# Copy branding assets (repo root)
COPY assets/ /app/assets/

# Copy shared/common code and legal documents used by the UI
COPY common/ /app/common/
COPY legal/ /app/legal/

# Install Python dependencies (from the web requirements.txt)
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir --retries 10 --timeout 60 -r requirements.txt

# Ensure start.sh is executable
RUN chmod +x /app/start.sh

# Default command: start Streamlit
CMD ["bash", "start.sh"]
