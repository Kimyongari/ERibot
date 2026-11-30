# 한국어 형태소 분석기(kagome v2 + kagome-dict-ko, mecab-ko-dic 2.1.1). BM25 키워드 검색 토큰에 씀(graph/morph.py)
FROM golang:1.24.4 AS kagome
WORKDIR /src
COPY tools/kagome_ko/go.mod tools/kagome_ko/go.sum tools/kagome_ko/main.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/kagome-ko .

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ERBOT_DATA_DIR=/data

# 전적 카드 이미지용 한글 폰트
RUN apt-get update && apt-get install -y --no-install-recommends fonts-nanum \
    && rm -rf /var/lib/apt/lists/*

COPY --from=kagome /out/kagome-ko /usr/local/bin/kagome-ko

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

VOLUME ["/data"]
CMD ["erbot", "bot"]
