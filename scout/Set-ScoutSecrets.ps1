# Windows PowerShell, interactive only. Send each key on stdin to GitHub CLI.
$ErrorActionPreference = 'Stop'
$repo = 'walldecores123-dev/qwen-engine'
$account = gh api user --jq .login
if ($LASTEXITCODE -ne 0 -or $account -ne 'walldecores123-dev') {
    throw 'Switch accounts using gh auth switch --user walldecores123-dev and retry.'
}
Add-Type -AssemblyName System.Windows.Forms
foreach ($key in 'BITQUERY_TOKEN','NVIDIA_API_KEY','HELIUS_API_KEY','BIRDEYE_API_KEY') {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = "Save $key"
    $form.Width = 520
    $form.Height = 170
    $form.StartPosition = 'CenterScreen'
    $label = New-Object System.Windows.Forms.Label
    $label.Text = "$repo | $key"
    $label.SetBounds(12,10,485,22)
    $box = New-Object System.Windows.Forms.TextBox
    $box.UseSystemPasswordChar = $true
    $box.SetBounds(12,38,475,24)
    $save = New-Object System.Windows.Forms.Button
    $save.Text = 'Save'
    $save.DialogResult = 'OK'
    $save.SetBounds(280,76,90,30)
    $skip = New-Object System.Windows.Forms.Button
    $skip.Text = 'Skip'
    $skip.DialogResult = 'Cancel'
    $skip.SetBounds(380,76,90,30)
    $form.Controls.AddRange(@($label,$box,$save,$skip))
    $form.CancelButton = $skip
    try {
        if ($form.ShowDialog() -eq 'OK' -and $box.Text.Trim().Length -gt 0) {
            $box.Text.Trim() | gh secret set $key --repo $repo
            if ($LASTEXITCODE -ne 0) { throw "Failed to save $key" }
            Write-Host "Saved $key"
        }
    } finally {
        $box.Clear()
        $form.Dispose()
    }
}
