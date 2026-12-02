"""Подготовка локального запуска. Запускается один раз после скачивания проекта."""
from pathlib import Path
import os
import shutil
import ssl
import subprocess
import sys
import urllib.request
import venv


ROOT = Path(__file__).resolve().parent
CERT_URL = "https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt"


def main():
    if sys.version_info < (3, 10):
        raise SystemExit("Нужен Python 3.10 или новее.")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if npm is None:
        raise SystemExit("Установите Node.js 22.12+ с npm, затем повторите настройку.")

    environment = ROOT / ".venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        print("Создаём окружение Python...", flush=True)
        venv.EnvBuilder(with_pip=True).create(environment)

    print("Устанавливаем зависимости...", flush=True)
    subprocess.run([str(python), "-m", "pip", "install", "-r", "requirements.txt"], cwd=ROOT, check=True)
    subprocess.run([npm, "ci", "--ignore-scripts", "--no-audit", "--fund=false"], cwd=ROOT, check=True)

    certificate = ROOT / "certs" / "russian_trusted_root_ca_pem.crt"
    if not certificate.is_file():
        print("Скачиваем сертификат GigaChat...", flush=True)
        with urllib.request.urlopen(CERT_URL, timeout=30) as response:
            data = response.read(64 * 1024)
        # Проверяем PEM до сохранения. Системное хранилище сертификатов не меняется.
        ssl.create_default_context(cadata=data.decode("ascii"))
        certificate.parent.mkdir(exist_ok=True)
        temporary = certificate.with_suffix(".tmp")
        temporary.write_bytes(data)
        temporary.replace(certificate)

    check = (
        "from zachet_back import app; c=app.test_client(); "
        "paths=['/', '/zachet.js', '/assets/katex/katex.min.js']; "
        "assert all(c.get(p).status_code == 200 for p in paths); "
        "print('Проверка сайта прошла.')"
    )
    subprocess.run([str(python), "-X", "utf8", "-c", check], cwd=ROOT, check=True)
    print("Готово. Команды запуска указаны в README.md.")


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        raise SystemExit(f"Настройка остановлена: {error}") from None
