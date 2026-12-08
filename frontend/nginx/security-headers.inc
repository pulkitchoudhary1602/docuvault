# nginx ignores the add_header lines of the server in any location that has its own, so each
# location includes this file.
add_header X-Content-Type-Options "nosniff" always;
add_header X-Frame-Options "DENY" always;
add_header Referrer-Policy "no-referrer" always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;
# connect-src 'self' includes WebSockets to the same host.
add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'" always;
# HSTS tells browsers to only use HTTPS. Set it where TLS is terminated, or uncomment it here if
# this container can only be reached through HTTPS:
# add_header Strict-Transport-Security "max-age=31536000" always;
