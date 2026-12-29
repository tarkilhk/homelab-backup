#!/bin/sh
# Exercise the actual nginx template without a network or real session service.
set -eu
cd "$(dirname "$0")"
{
  sed -e 's#${HB_SESSION_URL}#http://127.0.0.1:8090/check#g' \
      -e 's#${BACKEND_ORIGIN}#http://127.0.0.1:8080#g' nginx.conf
  cat <<'NGINX'
server {
  listen 127.0.0.1:8090;
  location /check {
    if ($http_x_hb_user) { return 403; }
    if ($http_authorization) { return 403; }
    if ($cookie_session != "valid") { return 401; }
    add_header X-HB-User verified;
    add_header X-HB-Role viewer;
    add_header X-HB-Proxy-Token private;
    add_header X-HB-Expires 2000000000;
    add_header X-HB-Session-CSRF session;
    return 204;
  }
}
server {
  listen 127.0.0.1:8080;
  location /api/ {
    return 200 "$http_x_hb_user $http_x_hb_role $http_x_hb_proxy_token $http_x_hb_expires $http_x_hb_session_csrf $http_x_hb_csrf $http_origin [$http_cookie] [$http_authorization]";
  }
}
NGINX
} | docker run -i --rm --network none --entrypoint sh nginx:alpine -ec '
  cat > /etc/nginx/conf.d/default.conf
  nginx -t
  nginx
  for path in / /api/v1/targets/ /index.html /api/docs /api/openapi.json; do
    denied=$(wget -S -O - --header="X-HB-Role: operator" "http://127.0.0.1$path" 2>&1 || true)
    echo "$denied" | grep -q "401 Unauthorized"
  done
  for path in /metrics /ready; do
    wget -S -O - --header="Cookie: session=valid" "http://127.0.0.1$path" 2>&1 | grep -q "404 Not Found"
  done
  for cookie in valid expired; do
    headers=$(curl -sSi -H "Cookie: session=$cookie" http://127.0.0.1/api/docs)
    echo "$headers" | grep -iq "Cache-Control: no-store"
  done
  wget -q -O /dev/null --header="Cookie: session=valid" http://127.0.0.1/
  result=$(wget -q -O - --header="Cookie: session=valid" --header="X-HB-User: forged" \
    --header="Authorization: Bearer forged" --header="X-HB-Role: operator" \
    --header="X-HB-Proxy-Token: forged" --header="X-HB-Session-CSRF: forged" \
    --header="X-HB-CSRF: client" --header="Origin: https://console.invalid" \
    --post-data="{}" http://127.0.0.1/api/v1/targets/)
  test "$result" = "verified viewer private 2000000000 session client https://console.invalid [] []"
'
