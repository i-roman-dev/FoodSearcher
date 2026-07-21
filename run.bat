@echo off
echo ========================================
echo  FoodSupplier AI Scout - Запуск...
echo ========================================
echo.

echo [1/3] Установка зависимостей...
pip install -r requirements.txt
if errorlevel 1 (
    echo Ошибка установки зависимостей!
    pause
    exit /b 1
)

echo.
echo [2/3] Проверка Ollama...
ollama --version >nul 2>&1
if errorlevel 1 (
    echo ВНИМАНИЕ: Ollama не установлен!
    echo Скачайте с https://ollama.com/download
    pause
    exit /b 1
)

echo.
echo [3/3] Запуск приложения...
echo Откроется браузер: http://localhost:8501
echo.
streamlit run app.py

pause