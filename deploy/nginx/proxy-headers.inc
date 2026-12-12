# Included by every proxied location in default.conf (nginx does not inherit
# proxy_set_header into a location that sets any header of its own).
proxy_set_header Host              $http_host;
proxy_set_header X-Real-IP         $remote_addr;
proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $fwd_proto;
proxy_set_header X-Forwarded-Host  $http_host;
