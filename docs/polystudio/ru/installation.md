# Установка, веса модели и обновление PolyStudio

[English](../en/installation.md) | Русский | [К оглавлению](../../../README.ru.md)

## 1. Установка через PolyStudio-Setup.exe

Основной способ установки для Windows 10 и Windows 11 (x64). Установщик включает портативный Python 3.12 с нужными библиотеками, оба движка (`CUDA 13` и `CUDA 12`) и redistributable-библиотеки NVIDIA CUDA Runtime / cuBLAS – отдельно ставить Python или CUDA Toolkit не нужно.

### Порядок установки

1. Скачай `PolyStudio-Setup.exe` со страницы **Releases** на GitHub. При желании проверь хэш файла в PowerShell (`Get-FileHash .\PolyStudio-Setup.exe -Algorithm SHA256`) по `SHA256SUMS.txt` из того же релиза.
2. Запусти `PolyStudio-Setup.exe`. Если Windows SmartScreen покажет предупреждение (файл без платной EV-подписи), нажми **Подробнее -> Выполнить в любом случае**.
3. Установка выполняется для текущего пользователя без прав администратора – по умолчанию в `%LOCALAPPDATA%\PolyStudio` (можно выбрать любую другую папку с правами записи на SSD, например `C:\PolyStudio`).
4. На экране диагностики установщик опросит `nvidia-smi`, проверит версию драйвера NVIDIA и наличие Microsoft Edge WebView2 Runtime, после чего подберёт ветку движка:
   - **CUDA 13** – для GTX 16-й серии и RTX 20 / 30 / 40 / 50 (требуется драйвер NVIDIA >= 580).
   - **CUDA 12** – для GTX 10-й серии Pascal (требуется драйвер NVIDIA >= 528, рекомендуется >= 576).
5. Нажми «Установить» и запусти `PolyStudio.exe`.

> На Windows 11 Microsoft Edge WebView2 Runtime уже встроен в систему. Если окно не открывается на Windows 10, установи WebView2 Runtime (Evergreen Standalone Installer x64) с сайта Microsoft.

## 2. Веса модели (скачиваются отдельно)

Веса нейросети в установщик не входят. Для запуска **Qwen4-35B-A3B** положи на SSD (NVMe или SATA) совместимый комплект GGUF-файлов:

| # | Роль | Обязательность | Назначение |
|---|---|---|---|
| 1 | Основная модель (Shard 1) | Обязательно | Основные веса и эксперты `Qwen4-35B-A3B` – подходит **любой** совместимый GGUF-квант от `IQ2` до `Q8` или файнтюн |
| 2 | Таблица N-gram PLE (Shard 2) | Обязательно | Послойные n-gram эмбеддинги Qwen4 (читаются напрямую с SSD без полной загрузки в ОЗУ) |
| 3 | Vision-проектор (`mmproj`) | По желанию | Зрение для скриншотов, картинок, страниц PDF и встроенных иллюстраций в документах |

Где брать веса: совместимые сборки доступны на [Hugging Face](https://huggingface.co/models?search=Qwen4-35B-A3B+GGUF) (например, [ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF), использованный в замерах README, или сборки Unsloth).

### Ориентиры по выбору кванта

PolyStudio читает заголовок выбранного GGUF-файла и сам пересчитывает распределение экспертов между VRAM, ОЗУ и SSD, а также объём KV-кэша:

- **6–8 ГБ VRAM + 16 ГБ ОЗУ:** лёгкие 2–3-битные кванты (`IQ2_S`, `Q2_K_XL`, `IQ3_XXS`) дают высокий процент горячих экспертов в видеопамяти и минимальное обращение к SSD.
- **12 ГБ VRAM + 16–32 ГБ ОЗУ:** работают 3–4-битные кванты (`IQ3_XXS`, `IQ3_S`, `IQ4_XS`).
- **16–24+ ГБ VRAM:** более лёгкие кванты помещаются в VRAM целиком, а для запаса по точности можно брать `Q4_K_M`, `Q5_K_M` или `Q6_K`.

После скачивания укажи папку с файлами на шаге 2 мастера и нажми **Выбрать папку с моделями (автопоиск)** – PolyStudio проверит заголовки GGUF и подставит пути автоматически, не давая перепутать файлы или подсунуть `mmproj` от другой модели. В `YourPC` можно добавить сразу несколько разных сборок `Qwen4-35B-A3B` и переключаться между ними прямо в шапке окна.

## 3. Первый запуск

При первом старте открывается 2-шаговый мастер настройки (язык интерфейса `RU / EN` переключается прямо в шапке мастера):

1. **Шаг 1 – Конфигурация ПК:** выполняется одноразовое сканирование железа. Мастер показывает видеокарту, доступную VRAM, схему подключения мониторов, ОЗУ, процессор и накопители. Любой параметр можно поправить вручную.
2. **Шаг 2 – Конфигурация модели:** выбери папку с GGUF-файлами или укажи пути вручную, при необходимости задай формат KV-кэша и своё короткое имя сборки, затем сохрани конфигурацию.

После настройки PolyStudio открывается сразу при **0 МБ VRAM** и не загружает модель в видеопамять без команды. Чтобы подгрузить веса в GPU, просто отправь сообщение в чат или нажми **Загрузить модель** в правом верхнем углу.

## 4. Обновление PolyStudio

### Встроенное автообновление (начиная с v1.1.0)

Через 6 секунд после запуска и далее каждые 4 часа PolyStudio тихо проверяет свежие релизы в репозитории GitHub. Все загрузки разрешены только с официальных доменов GitHub и обязательно проверяются по SHA-256 перед применением.

Работают два сценария:

- **Быстрое обновление приложения (`PolyStudio-App.zip`):** если движок `strata-poly` и встроенный Python не менялись, PolyStudio сама в фоне скачивает лёгкий архив, проверяет SHA-256 и показывает синюю кнопку **Перезапустить и обновить →** в левой панели между заголовком `PolyStudio` и кнопкой **+ Новый чат**. По клику движок останавливается, файлы приложения обновляются, устаревшие удаляются, а PolyStudio перезапускается сама.
- **Полное обновление (`PolyStudio-Setup.exe`):** если в релизе обновился C++/CUDA движок или Python, PolyStudio не качает гигабайтный файл в фоне без спроса – появляется кнопка уведомления, а скачать установщик с индикатором прогресса и запустить тихое обновление с автоперезапуском можно из **Настройки -> Обновления**.

Управление автопроверкой и фоновой загрузкой находится в **Настройки -> Обновления**. Если приложение запущено из локального git-репозитория с папкой `.git`, кнопка автоприменения намеренно отключена, чтобы не перезаписать твои правки в исходниках.

### Ручное обновление через `PolyStudio-Setup.exe` (в том числе с v1.0.0 на v1.1.0)

Для перехода с v1.0.0 на v1.1.0 нужно один раз обновить приложение через установщик – после этого заработает встроенное обновление:

1. Скачай новый `PolyStudio-Setup.exe` и выбери **ту же папку**, куда уже установлена PolyStudio.
2. Установщик сравнит версии четырёх компонентов (приложение, Python runtime, движок, библиотеки CUDA) и снимет галочки с уже актуальных.
3. Пользовательские данные сохраняются полностью при любом способе обновления:
   - папка `chats/` (переписки, проекты, профиль ПК, глобальные правила и скиллы);
   - добавленные внешние MCP-серверы и ручные правки в `terminal/strata-qwen4-*.json`.

При обновлении поверх старой сборки `PolyStrata Studio` установщик обновит лаунчер до `PolyStudio.exe`, сохранив чаты и проектные правила (старые папки `.polystrata/rules` и `.polystrata/skills` продолжают читаться автоматически).

## 5. Запуск из исходников (для разработчиков)

1. Установи **Python 3.12 (x64)** (удобнее всего через `uv`).
2. Создай виртуальное окружение в `terminal\.venv` и поставь сначала зависимости движка, затем зависимости оболочки:
   ```powershell
   uv venv --python 3.12 terminal\.venv
   uv pip install --python terminal\.venv\Scripts\python.exe -r terminal\requirements.txt
   uv pip install --python terminal\.venv\Scripts\python.exe pywebview pypdf pypdfium2 ddgs beautifulsoup4 lxml primp
   ```
3. Размести бинарники движка PolyStrata (`strata-poly.exe`, `strata-vision.exe`, `BUILD.json`) в `terminal\engine-poly\` (CUDA 13) и/или `terminal\engine-poly-cuda12\` (CUDA 12), а библиотеки CUDA Runtime (`cublas64_*.dll`, `cudart64_*.dll` и т.д.) – в `terminal\cuda13_libs\` или `terminal\cuda12_libs\` (для CUDA 13 также подходят колёса `nvidia-cublas` и `nvidia-cuda-runtime` в `.venv`).
4. Токенизатор Qwen4 при первом сохранении настроек извлекается из выбранного GGUF-файла автоматически, а профиль экспертов подхватывается из `terminal\data\expert-profile-qwen4.txt`.
5. Запусти приложение:
   ```powershell
   .\start_qwen4_native_app.bat
   ```
   Или напрямую:
   ```powershell
   .\terminal\.venv\Scripts\python.exe .\chat_ui\polystrata_app.py --port 8080
   ```

### Сборка собственного `PolyStudio.exe`, `PolyStudio-App.zip` и `PolyStudio-Setup.exe`

Потребуются:
- `g++` и `windres` (например, MSYS2 UCRT64);
- **Inno Setup 6** (`ISCC.exe`);
- standalone CPython 3.12, установленный через `uv python install 3.12`;
- готовые движки и DLL в `terminal\engine-poly\`, `terminal\engine-poly-cuda12\`, `terminal\cuda13_libs\` (или `.venv\Lib\site-packages\nvidia\cu13\bin\x86_64`) и `terminal\cuda12_libs\`.

```powershell
# 1. Сборка нативного лаунчера PolyStudio.exe
windres installer\launcher.rc -O coff -o $env:TEMP\ps_res.o
g++ -O2 -s -municode -mwindows -static -static-libgcc -static-libstdc++ installer\launcher.cpp $env:TEMP\ps_res.o -o PolyStudio.exe -luser32 -lkernel32

# 2. Сборка чистого каталога dist\stage\ и дельта-архива dist\PolyStudio-App.zip
.\terminal\.venv\Scripts\python.exe installer\stage_installer.py

# 3. Компиляция установщика dist\PolyStudio-Setup.exe
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" installer\polystudio.iss

# 4. Генерация dist\release-manifest.json и dist\SHA256SUMS.txt
.\terminal\.venv\Scripts\python.exe installer\stage_installer.py --finalize
```
