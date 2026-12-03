#!/usr/bin/env bash
set -euo pipefail

APP_ID="drivercenter"
APP_NAME="Драйвер-центр"
SRC_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_HOME/driver-center"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="$DATA_HOME/applications"

say() {
    printf '%s\n' "$*"
}

die() {
    printf 'Ошибка: %s\n' "$*" >&2
    exit 1
}

command -v python3 >/dev/null 2>&1 || die "не найден python3. Установите Python 3.10 или новее."

PYTHON_BIN="$(command -v python3)"
"$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "нужен Python 3.10 или новее."

mkdir -p "$APP_DIR" "$BIN_DIR" "$APPS_DIR"

if [[ "$SRC_DIR" != "$APP_DIR" ]]; then
    install -m 0644 "$SRC_DIR/drivercenter.py" "$APP_DIR/drivercenter.py"
    install -m 0644 "$SRC_DIR/drivercenter.svg" "$APP_DIR/drivercenter.svg"
fi

if "$PYTHON_BIN" -c 'import PySide6' >/dev/null 2>&1; then
    RUN_PY="$PYTHON_BIN"
else
    VENV_PY="$APP_DIR/venv/bin/python"
    if [[ ! -x "$VENV_PY" ]]; then
        say "PySide6 не найден. Создаю локальное окружение…"
        "$PYTHON_BIN" -m venv "$APP_DIR/venv" \
            || die "не удалось создать venv. Установите пакет python3-venv."
    fi
    if ! "$VENV_PY" -c 'import PySide6' >/dev/null 2>&1; then
        say "Устанавливаю PySide6 локально. Это может занять несколько минут…"
        "$VENV_PY" -m pip install --disable-pip-version-check --upgrade pip
        "$VENV_PY" -m pip install --disable-pip-version-check "PySide6>=6.5" \
            || die "не удалось установить PySide6. Проверьте интернет и python3-pip."
    fi
    RUN_PY="$VENV_PY"
fi

cat > "$APP_DIR/run.sh" <<EOF
#!/usr/bin/env bash
exec "$RUN_PY" "$APP_DIR/drivercenter.py" "\$@"
EOF
chmod 0755 "$APP_DIR/run.sh"

cat > "$APPS_DIR/$APP_ID.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.1
Name=$APP_NAME
Name[ru]=$APP_NAME
Comment=Проверка и установка драйверов и прошивок
Comment[ru]=Проверка и установка драйверов и прошивок
Exec="$APP_DIR/run.sh"
Icon=$APP_DIR/drivercenter.svg
Terminal=false
Categories=System;Settings;Qt;
StartupWMClass=$APP_ID
EOF
chmod 0755 "$APPS_DIR/$APP_ID.desktop"

ln -sf "$APP_DIR/run.sh" "$BIN_DIR/$APP_ID"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

if ! QT_QPA_PLATFORM=offscreen "$APP_DIR/run.sh" --check >/dev/null 2>&1; then
    die "программа установлена, но проверка запуска не прошла. Запустите $APP_DIR/run.sh в терминале и посмотрите сообщение."
fi

if ! command -v lspci >/dev/null 2>&1; then
    say ""
    say "Внимание: не найден lspci. Установите pciutils, иначе проверка PCI не сработает:"
    say "  sudo pacman -S --needed pciutils"
fi
if ! command -v pkexec >/dev/null 2>&1; then
    say ""
    say "Внимание: не найден pkexec (polkit). Установка драйверов из программы"
    say "будет недоступна, пока вы не установите polkit."
fi

say ""
say "Готово."
say "Запуск из меню приложений: Система → $APP_NAME"
if [[ ":$PATH:" == *":$BIN_DIR:"* ]]; then
    say "Запуск из терминала: $APP_ID"
else
    say "Запуск из терминала: $BIN_DIR/$APP_ID"
fi
say "Установлено в: $APP_DIR"
