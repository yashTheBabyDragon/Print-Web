# Stage 1: Build Vite + React + TypeScript bundle
FROM node:22-alpine AS builder

WORKDIR /app

COPY package.json package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY . .
RUN npm run build

# Stage 2: Serve static bundle via Nginx and proxy /api -> backend:8000
FROM nginx:1.27-alpine

RUN printf '%s\n' \
    'limit_req_zone $binary_remote_addr zone=printweb_auth:10m rate=120r/m;' \
    '' \
    'upstream backend_api {' \
    '    server backend:8000;' \
    '    keepalive 32;' \
    '}' \
    '' \
    'server {' \
    '    listen 80;' \
    '    server_name _;' \
    '    client_max_body_size 100M;' \
    '' \
    '    root /usr/share/nginx/html;' \
    '    index index.html;' \
    '' \
    '    add_header X-Content-Type-Options "nosniff" always;' \
    '    add_header X-Frame-Options "SAMEORIGIN" always;' \
    '    add_header Referrer-Policy "strict-origin-when-cross-origin" always;' \
    '    add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;' \
    '    add_header Content-Security-Policy "default-src '\''self'\''; script-src '\''self'\''; style-src '\''self'\'' '\''unsafe-inline'\'' https://fonts.googleapis.com; font-src '\''self'\'' https://fonts.gstatic.com data:; img-src '\''self'\'' data: blob:; connect-src '\''self'\''" always;' \
    '' \
    '    gzip on;' \
    '    gzip_proxied any;' \
    '    gzip_vary on;' \
    '    gzip_comp_level 4;' \
    '    gzip_min_length 1024;' \
    '    gzip_types text/plain text/css text/javascript application/javascript application/json image/svg+xml;' \
    '' \
    '    location /api/auth/ {' \
    '        limit_req zone=printweb_auth burst=60 nodelay;' \
    '        limit_req_status 429;' \
    '        proxy_pass http://backend_api;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_set_header Connection "";' \
    '        proxy_read_timeout 60s;' \
    '        proxy_send_timeout 60s;' \
    '    }' \
    '' \
    '    location /api/jobs/upload {' \
    '        proxy_pass http://backend_api;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_set_header Connection "";' \
    '        proxy_request_buffering off;' \
    '        client_body_buffer_size 1m;' \
    '        proxy_read_timeout 300s;' \
    '        proxy_send_timeout 300s;' \
    '    }' \
    '' \
    '    location ~ ^/api/jobs/[0-9]+/parts$ {' \
    '        proxy_pass http://backend_api;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_set_header Connection "";' \
    '        proxy_request_buffering off;' \
    '        client_body_buffer_size 1m;' \
    '        proxy_read_timeout 300s;' \
    '        proxy_send_timeout 300s;' \
    '    }' \
    '' \
    '    location ~ ^/api/jobs/[0-9]+/(gcode|stl|mesh)$ {' \
    '        proxy_pass http://backend_api;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_set_header Connection "";' \
    '        proxy_buffering off;' \
    '        proxy_read_timeout 300s;' \
    '        proxy_send_timeout 300s;' \
    '    }' \
    '' \
    '    location ~ ^/api/jobs/[0-9]+/parts/[0-9]+/mesh$ {' \
    '        proxy_pass http://backend_api;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_set_header Connection "";' \
    '        proxy_buffering off;' \
    '        proxy_read_timeout 300s;' \
    '        proxy_send_timeout 300s;' \
    '    }' \
    '' \
    '    location /api/ {' \
    '        proxy_pass http://backend_api;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_set_header Connection "";' \
    '        proxy_read_timeout 300s;' \
    '        proxy_send_timeout 300s;' \
    '    }' \
    '' \
    '    location /assets/ {' \
    '        expires 1y;' \
    '        add_header Cache-Control "public, immutable";' \
    '        add_header X-Content-Type-Options "nosniff" always;' \
    '        add_header X-Frame-Options "SAMEORIGIN" always;' \
    '        add_header Referrer-Policy "strict-origin-when-cross-origin" always;' \
    '        add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;' \
    '        add_header Content-Security-Policy "default-src '\''self'\''; script-src '\''self'\''; style-src '\''self'\'' '\''unsafe-inline'\'' https://fonts.googleapis.com; font-src '\''self'\'' https://fonts.gstatic.com data:; img-src '\''self'\'' data: blob:; connect-src '\''self'\''" always;' \
    '    }' \
    '' \
    '    location / {' \
    '        try_files $uri $uri/ /index.html;' \
    '        add_header Cache-Control "no-cache";' \
    '        add_header X-Content-Type-Options "nosniff" always;' \
    '        add_header X-Frame-Options "SAMEORIGIN" always;' \
    '        add_header Referrer-Policy "strict-origin-when-cross-origin" always;' \
    '        add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;' \
    '        add_header Content-Security-Policy "default-src '\''self'\''; script-src '\''self'\''; style-src '\''self'\'' '\''unsafe-inline'\'' https://fonts.googleapis.com; font-src '\''self'\'' https://fonts.gstatic.com data:; img-src '\''self'\'' data: blob:; connect-src '\''self'\''" always;' \
    '    }' \
    '}' \
    > /etc/nginx/conf.d/default.conf

COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -qO- http://127.0.0.1:80/ >/dev/null 2>&1 || exit 1

CMD ["nginx", "-g", "daemon off;"]
