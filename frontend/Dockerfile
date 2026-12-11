# --- Build the web app ---
FROM node:26.14.0-bookworm-slim AS build

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# --- Serve it ---
FROM nginxinc/nginx-unprivileged:1.31.7-alpine3.24

# Docker reuses the result of the next command until this changes. CI sets it to the date.
ARG SECURITY_UPDATES=none
USER root
RUN echo "Security updates: $SECURITY_UPDATES" && apk upgrade --no-cache
USER 101

# DOCUVAULT_TRUSTED_PROXY: the address or subnet of a proxy in front of it. By default, none.
# At startup, the image fills in the variables of the template. Only those that start with
# DOCUVAULT_, because nginx has variables of its own.
ENV NGINX_ENVSUBST_FILTER=^DOCUVAULT_ \
    DOCUVAULT_MAX_BODY_SIZE=21m \
    DOCUVAULT_TRUSTED_PROXY=127.0.0.1

COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY nginx/security-headers.inc /etc/nginx/security-headers.inc
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080

HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=3 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
