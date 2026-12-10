param([string] $AfterSaveScript)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Magi2Credential.ps1')

$callback = $null
if ($AfterSaveScript) {
    $callback = Get-Item -LiteralPath $AfterSaveScript
    if ($callback.PSIsContainer -or $callback.Extension -ne '.ps1') {
        throw 'The callback must be a local PowerShell script.'
    }
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object Windows.Forms.Form
$form.Text = 'MAGI-2 API Key 设置'
$form.ClientSize = New-Object Drawing.Size(525, 193)
$form.StartPosition = [Windows.Forms.FormStartPosition]::CenterScreen
$form.FormBorderStyle = [Windows.Forms.FormBorderStyle]::FixedDialog
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.AutoScaleMode = [Windows.Forms.AutoScaleMode]::Dpi

$label = New-Object Windows.Forms.Label
$label.Text = '输入 Sand AI 组织的 API Key'
$label.SetBounds(20, 18, 485, 24)
$form.Controls.Add($label)

$keyBox = New-Object Windows.Forms.TextBox
$keyBox.UseSystemPasswordChar = $true
$keyBox.SetBounds(20, 47, 485, 28)
$form.Controls.Add($keyBox)

$hint = New-Object Windows.Forms.Label
$hint.Text = '密钥经 Windows 加密后保存到当前账户。'
$hint.SetBounds(20, 82, 485, 24)
$form.Controls.Add($hint)

$status = New-Object Windows.Forms.Label
$status.ForeColor = [Drawing.Color]::Firebrick
$status.SetBounds(20, 108, 485, 25)
$form.Controls.Add($status)

$save = New-Object Windows.Forms.Button
$save.Text = if ($callback) { '保存并继续' } else { '保存' }
$save.SetBounds(315, 145, 95, 30)
$form.Controls.Add($save)
$form.AcceptButton = $save

$cancel = New-Object Windows.Forms.Button
$cancel.Text = '取消'
$cancel.DialogResult = [Windows.Forms.DialogResult]::Cancel
$cancel.SetBounds(420, 145, 85, 30)
$form.Controls.Add($cancel)
$form.CancelButton = $cancel

$save.Add_Click({
    $key = $keyBox.Text.Trim()
    if ($key -cnotmatch '\A[\x21-\x7E]+\z') {
        $status.Text = '请输入 API Key，字符之间不可有空格。'
        return
    }

    try {
        Write-Magi2Key -Key $key
    } catch {
        $status.Text = '保存失败，请检查当前 Windows 账户的本地写入权限。'
        return
    } finally {
        $key = $null
    }
    $keyBox.Clear()
    $form.DialogResult = [Windows.Forms.DialogResult]::OK
})

try {
    $form.ActiveControl = $keyBox
    $result = $form.ShowDialog()
} finally {
    $keyBox.Clear()
    $form.Dispose()
}

if ($result -eq [Windows.Forms.DialogResult]::OK) {
    if ($callback) {
        & $callback.FullName
    } else {
        [void][Windows.Forms.MessageBox]::Show('API Key 已保存到本机。', 'MAGI-2')
    }
}
