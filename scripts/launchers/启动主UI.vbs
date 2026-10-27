Option Explicit
Dim shell, fs, root, python, configured
Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
root = fs.GetParentFolderName(fs.GetParentFolderName(fs.GetParentFolderName(WScript.ScriptFullName)))
shell.CurrentDirectory = root
configured = shell.Environment("PROCESS")("MAPLETOOL_PYTHON")
If Len(configured) > 0 Then
    python = fs.BuildPath(fs.GetParentFolderName(configured), "pythonw.exe")
Else
    python = fs.BuildPath(root, ".venv\Scripts\pythonw.exe")
End If
If Not fs.FileExists(python) Then
    MsgBox "Cannot find pythonw.exe. Please restore the project Python environment.", 16, "MAPLETOOL"
    WScript.Quit 1
End If
shell.Run Chr(34) & python & Chr(34) & " -m src.ui.host", 1, False
