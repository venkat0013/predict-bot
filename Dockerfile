FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py feed.py store.py ./
COPY static ./static
RUN useradd -u 10001 -m bot
USER 10001
ENV HOST=0.0.0.0 PORT=5000
EXPOSE 5000
CMD ["python", "-u", "bot.py"]