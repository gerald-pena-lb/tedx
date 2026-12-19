# Official Playwright image: Ubuntu 24.04 + Python 3.12 + Chromium and its system libraries preinstalled.
# Version must match playwright in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.48.0-noble
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --break-system-packages -r requirements.txt
COPY tedx_agent ./tedx_agent
ENV PYTHONUNBUFFERED=1
CMD ["python3", "-m", "tedx_agent.bot"]
