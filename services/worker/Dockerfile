FROM python:3.10-slim

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Copy the entire repo so imports from common/ & top-level modules work
COPY . /app

# Install worker deps only
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r services/worker/requirements.txt

# Ensure repo-root imports work: from common..., etc.
ENV PYTHONPATH=/app

# Use the start script (preferred)
RUN chmod +x services/worker/start.sh
CMD ["bash", "-lc", "exec services/worker/start.sh"]

# (Alternative: run directly)
# CMD ["python", "services/worker/trading_worker.py"]
# CMD ["python", "services/worker/main_user_isolated.py"]
