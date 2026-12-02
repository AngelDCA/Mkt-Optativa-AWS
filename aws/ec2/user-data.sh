#!/bin/bash
# =============================================================================================
#  User data para la instancia EC2 (Amazon Linux 2023) que sirve la app Flask.
#  Se ejecuta UNA vez, como root, al crear la instancia.
#  1) Pega este script en «Advanced details ▸ User data» al lanzar la instancia.
#  2) Cambia REPO_URL por la URL de tu repositorio (o sube el código con scp: ver documento).
# =============================================================================================
set -euxo pipefail
REPO_URL="https://github.com/TU_USUARIO/marketplace-flask.git"
APP=/opt/marketplace

dnf update -y
dnf install -y python3.11 python3.11-pip git nginx

git clone "$REPO_URL" "$APP" || mkdir -p "$APP"
python3.11 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --upgrade pip
[ -f "$APP/requirements.txt" ] && "$APP/.venv/bin/pip" install -r "$APP/requirements.txt"

# Servicio systemd (Gunicorn) y proxy Nginx
cp "$APP/aws/ec2/marketplace.service" /etc/systemd/system/marketplace.service || true
cp "$APP/aws/ec2/nginx-marketplace.conf" /etc/nginx/conf.d/marketplace.conf || true
chown -R ec2-user:ec2-user "$APP"
systemctl daemon-reload
systemctl enable --now nginx
# La app arranca cuando exista /opt/marketplace/.env (ver documento, sección EC2)
systemctl enable marketplace
