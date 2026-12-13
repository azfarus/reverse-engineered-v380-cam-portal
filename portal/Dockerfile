FROM python:3.12-slim

ENV TZ=Asia/Dhaka \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tzdata ca-certificates \
 && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
 && echo $TZ > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

RUN mkdir -p /app/static \
 && python3 -c "import urllib.request; urllib.request.urlretrieve('https://cdn.jsdelivr.net/npm/hls.js@1.5.20/dist/hls.min.js', '/app/static/hls.min.js')"

RUN mkdir -p /app/models
COPY app.py v380_live.py v380_ctl.py detector.py recindex.py ./
COPY tools ./tools
COPY static ./static

ENV DATA_DIR=/data \
    REC_DIR=/recordings \
    HLS_DIR=/hls

EXPOSE 8099
CMD ["gunicorn", "-b", "0.0.0.0:8099", "-w", "1", "--threads", "16", "--timeout", "300", "app:app"]
