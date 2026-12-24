; Neurova NSIS 安装后钩子（tauri.conf.json windows.nsis.installerHooks 注入）
;
; 升级安装（1.0.0 → 1.0.1-beta1 起）：若旧数据与运行时解释器已在位，安装完成后
; 立刻跑数据库升级脚本（检测各库 PRAGMA user_version 并应用未执行迁移）。
; 首次安装 / 运行时尚未下载：跳过，后端首启时 bootstrapRuntimeServices() 会同口径兜底。

!macro NSIS_HOOK_POSTINSTALL
  IfFileExists "$INSTDIR\backend\data\*.db" 0 neurovaDbUpgradeDone
  IfFileExists "$INSTDIR\backend\runtime\python\python.exe" 0 neurovaDbUpgradeDone
  DetailPrint "正在检测并升级数据库..."
  nsExec::ExecToLog 'cmd /c if not exist "$INSTDIR\backend\logs" mkdir "$INSTDIR\backend\logs" & cd /d "$INSTDIR\backend" && "runtime\python\python.exe" -m neurova.core.db_upgrade --data-dir "data" >> "logs\db_upgrade.log" 2>&1'
  Pop $0
neurovaDbUpgradeDone:
!macroend
