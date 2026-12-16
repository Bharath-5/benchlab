# sysprep.ps1 - reboot the Windows worker exactly once.
# Run by WindowsWorker.reboot_and_wait(); the controller then waits until the boot time
# (Win32_OperatingSystem.LastBootUpTime) changes and the desktop user is logged in again.
#
# Add any pre-reboot prep here (power plan, stop services, clear shader caches...).
$ErrorActionPreference = 'Stop'

# shutdown.exe hands the reboot to Windows, so it survives the SSH session ending
# (Windows OpenSSH kills a session's own processes when it closes).
shutdown.exe /r /t 5 /f /c "benchlab sysprep reboot"
