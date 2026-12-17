FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 非rootユーザーを作成
RUN addgroup --system --gid 1000 appgroup && \
    adduser --system --uid 1000 --ingroup appgroup --no-create-home appuser

# 所有権を非rootユーザーに変更してコピー
COPY --chown=appuser:appgroup . .

# 以降の実行を非rootユーザーに切り替え
USER appuser

EXPOSE 8000

# Render は環境変数 PORT を渡す。無ければ 8000。
# --ws-max-size: WebSocket 1メッセージの上限（約2MB）
CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --ws-max-size 2000000"]
