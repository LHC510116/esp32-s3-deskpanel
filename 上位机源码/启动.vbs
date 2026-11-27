Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
py = "C:\Users\33195\AppData\Local\Programs\Python\Python311\pythonw.exe"
sh.CurrentDirectory = here
sh.Run """" & py & """ """ & here & "\main.py""", 0, False