# PostgreSQL 16 + Apache AGE(그래프, Cypher) + pgvector(벡터 검색)
FROM apache/age:release_PG16_1.6.0

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16-pgvector \
    && rm -rf /var/lib/apt/lists/*

COPY init.sql /docker-entrypoint-initdb.d/10-erbot.sql
