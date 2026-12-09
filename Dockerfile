FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py store.py access_control.py lead_lists.py ./
RUN useradd --uid 10001 --create-home leadbot && mkdir -p /app/data /app/logs && chown leadbot:leadbot /app/data /app/logs
USER leadbot
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
