# Enterprise Flat Sensor

`python:3.11-alpine` container script that folds normalized auth/syslog/
Suricata/auditd events from the shared logs volume into
`/logs/sensor_events.jsonl` for replay and TTD measurement.
