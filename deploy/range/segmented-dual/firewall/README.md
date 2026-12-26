# Segmented Dual Firewall Rules

`rules.sh` runs in the `firewall` container with `CAP_NET_ADMIN`, enables
IPv4 forwarding and installs inter-segment rules (blocking cross-segment SSH
by default). Readiness refuses the profile when the capability is missing.
