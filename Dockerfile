FROM python:3.10-slim

WORKDIR /app

# ติดตั้ง FFmpeg (จำเป็นสำหรับเล่นเพลง) และ gcc (บางครั้งจำเป็นตอน pip install)
RUN apt-get update && apt-get install -y ffmpeg gcc

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "main.py"]