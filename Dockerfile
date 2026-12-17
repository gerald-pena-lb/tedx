FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && python -m playwright install --with-deps chromium
COPY tedx_agent ./tedx_agent
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "tedx_agent.bot"]
