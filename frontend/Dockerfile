FROM node:22-alpine AS build
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
ARG VITE_GRAFANA_URL=http://localhost:3000
ARG VITE_PHOENIX_URL=http://localhost:6006
ENV VITE_GRAFANA_URL=$VITE_GRAFANA_URL VITE_PHOENIX_URL=$VITE_PHOENIX_URL
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /build/dist /usr/share/nginx/html
EXPOSE 8080
