# syntax=docker/dockerfile:1
# Production-образ Bento-дашборда (Next.js 15, standalone-вывод).
#
# Контекст сборки — КОРЕНЬ репозитория: дашборду нужен config/orchestrator.json
# уровнем выше web/ (next.config.ts → outputFileTracingIncludes).
#   docker build -f web/Dockerfile -t ai-dev-orchestrator-web:latest .
#   docker build -f web/Dockerfile --build-arg NEXT_PUBLIC_API_URL=https://api.example.com ...
# docker-compose.yml делает это автоматически (context: . / dockerfile: web/Dockerfile).
#
# Multi-stage: deps (npm ci по package-lock.json) → builder (next build) → runner.
# Рантайм — node:20-alpine от непривилегированного пользователя nextjs.

FROM node:20-alpine AS deps
WORKDIR /app/web
ENV NEXT_TELEMETRY_DISABLED=1
# package-lock.json обязателен: npm ci ставит строго зафиксированное дерево зависимостей.
COPY web/package.json web/package-lock.json ./
RUN npm ci

FROM node:20-alpine AS builder
WORKDIR /app/web
ENV NEXT_TELEMETRY_DISABLED=1 \
    BUILD_STANDALONE=1
COPY --from=deps /app/web/node_modules ./node_modules
COPY web/ ./
# Конфиг ядра лежит вне web/: кладём его на ../config относительно корня приложения.
COPY config/orchestrator.json /app/config/orchestrator.json
# NEXT_PUBLIC_API_URL инлайнится в бандл на этапе сборки (публичный адрес, не секрет).
# API_ACCESS_KEY сюда НЕ передаётся: секрет приходит контейнеру в рантайме
# (docker-compose.yml → environment) и читается только серверными Route Handlers,
# поэтому в клиентский бандл и слои образа ключ не попадает.
ARG NEXT_PUBLIC_API_URL=http://127.0.0.1:8000
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL}
RUN npm run build

FROM node:20-alpine AS runner
WORKDIR /app/web
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0 \
    ORCHESTRATOR_CONFIG_PATH=/app/config/orchestrator.json
# Отдельный непривилегированный пользователь рантайма.
RUN addgroup --system --gid 1001 nodejs \
    && adduser --system --uid 1001 --ingroup nodejs --no-create-home nextjs
COPY --from=builder --chown=nextjs:nodejs /app/web/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/web/.next/static ./.next/static
COPY --from=builder --chown=nextjs:nodejs /app/web/public ./public
COPY --from=builder --chown=root:root /app/config/orchestrator.json /app/config/orchestrator.json
# Каталог кэша Next.js должен быть доступен на запись пользователю nextjs.
RUN mkdir -p /app/web/.next/cache && chown -R nextjs:nodejs /app/web/.next

USER nextjs

EXPOSE 3000

# Дашборд отдаёт 200 на главной, когда сервер поднялся (busybox wget из alpine).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:3000/"]

CMD ["node", "server.js"]
