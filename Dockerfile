# 検証・運用の環境をそのまま再現するためのイメージ。
# 秘密情報（.env）と相場データ・台帳はイメージに入れない（.dockerignore）。
# データは実行時にフォルダごとつなぐ（Makefile の docker-* を参照）。
# Cloud Run では deploy/entrypoint.sh から起動する（docs/cloud-run.md）。

# 台帳を Cloud Storage へ複製する道具（Cloud Run で使う）
FROM litestream/litestream:0.3.13 AS litestream

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 依存を先に入れる。版とハッシュは requirements.lock に固定したもの（make lock で作り直す）。
# ロックが変わらなければ、コードだけ変えたときにここからやり直さずに済む。開発用（Jupyter など）は入れない
COPY requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock
COPY pyproject.toml README.md CHANGELOG.md ./
COPY src ./src
RUN pip install --no-deps -e .

COPY scripts ./scripts
COPY tests ./tests
COPY .streamlit ./.streamlit
COPY Makefile .env.example ./
COPY deploy ./deploy
COPY --from=litestream /usr/local/bin/litestream /usr/local/bin/litestream

# root では動かさない
RUN useradd --create-home --uid 1000 app && mkdir -p data state /var/ledger \
    && chown -R app:app /app /var/ledger
USER app

# 凍結した版を記録するための Git の版（コンテナの中には Git が無いので、作るときに渡す）
ARG JQBT_VERSION=unknown
ENV JQBT_VERSION=${JQBT_VERSION}

# GUI: コンテナの中では全インターフェースで待ち受ける。
# 外への公開は、ホスト側で 127.0.0.1 に絞る（docker run -p 127.0.0.1:8501:8501）
ENV STREAMLIT_SERVER_ADDRESS=0.0.0.0
EXPOSE 8501

CMD ["pytest", "-q"]
