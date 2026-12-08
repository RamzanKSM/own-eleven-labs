# Вычислитель Windows

Из PowerShell с повышенными правами под учётной записью, которой доступно окружение видеосистемы, выполните .\windows\install.ps1. Введите токен из раздела «ПК» студии в скрытом приглашении. Установщик копирует программу в %LOCALAPPDATA%\LimanVoice и регистрирует задачу LimanVoice при старте Windows. Для замены токена остановите задачу и повторите установку.

Остановка — Stop-ScheduledTask LimanVoice. Запуск — Start-ScheduledTask LimanVoice. Для обслуживания на несколько перезагрузок используйте Disable-ScheduledTask и затем Enable-ScheduledTask. Для диагностики проверьте Get-ScheduledTaskInfo LimanVoice, состояние ПК в студии и доступность HTTPS. Для запуска в консоли остановите задачу и выполните:

~~~powershell
& D:\DeveloperStaff\tools\venv-audio\Scripts\python.exe "$env:LOCALAPPDATA\LimanVoice\worker.py"
~~~

В каталоге программы voices содержит приватный кэш образцов, outbox.sqlite — подтверждаемые результаты и ошибки. Сохраните этот каталог при обновлении. Порт 13900 нужен только локальному процессу синтеза. Вычислитель освобождает GPU после каждой реплики.
