FROM node:22-alpine AS frontend
WORKDIR /src

COPY desk/package.json desk/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY desk/ ./
RUN npm run build

FROM nginx:alpine
COPY panel/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=frontend /src/dist/ /usr/share/nginx/html/

# Only static assets and a same-origin API gateway. No published HTML or DB.
EXPOSE 80

