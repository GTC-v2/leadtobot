FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py store.py ./
RUN useradd --uid 10001 --create-home leadbot && mkdir -p /app/data && chown leadbot:leadbot /app/data
USER leadbot
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
