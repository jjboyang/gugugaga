# Input is a JSON array on stdin. The only target is a QQMusic main window.
$ErrorActionPreference = 'Stop'
$op, $title, $artist = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$apps = @(Get-Process -Name QQMusic -ErrorAction SilentlyContinue)
if (!$apps.Count) { 'absent'; exit }
$wins = @($apps | Where-Object { $_.MainWindowHandle -ne 0 })
if ($wins.Count -ne 1) { 'waiting'; exit }
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::FromHandle($wins[0].MainWindowHandle)
if ($root.Current.ProcessId -ne $wins[0].Id) { exit }
$scope = [System.Windows.Automation.TreeScope]::Descendants
function Find-QQControl($parent, $type) {
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $type)
    $parent.FindAll($scope, $condition) | Where-Object {
        $_.Current.IsEnabled -and !$_.Current.IsOffscreen
    }
}
function Invoke-QQButton($parent, $pattern) {
    $buttons = @(Find-QQControl $parent ([System.Windows.Automation.ControlType]::Button) |
        Where-Object { $_.Current.Name -match $pattern })
    if ($buttons.Count -ne 1) { 'waiting'; exit }
    $buttons[0].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    'sent'
}
if ($op -eq 'pause') {
    Invoke-QQButton $root '^(暂停|暂停播放|Pause)$'
} elseif ($op -eq 'probe' -or $op -eq 'search') {
    $edits = @(Find-QQControl $root ([System.Windows.Automation.ControlType]::Edit) |
        Where-Object { !$_.Current.IsPassword -and
            ($_.Current.Name -match '搜索|搜歌|Search' -or $_.Current.AutomationId -match 'search') })
    if ($edits.Count -ne 1) { 'waiting'; exit }
    if ($op -eq 'probe') { 'ready'; exit }
    $edit = $edits[0].GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    if ($edit.Current.IsReadOnly) { exit }
    $edit.SetValue("$title $artist")
    Invoke-QQButton $root '^(搜索|搜歌|Search)$'
} elseif ($op -eq 'play') {
    $rows = @(Find-QQControl $root ([System.Windows.Automation.ControlType]::ListItem))
    $rows += @(Find-QQControl $root ([System.Windows.Automation.ControlType]::DataItem))
    $hits = @($rows | Where-Object {
        $names = @(Find-QQControl $_ ([System.Windows.Automation.ControlType]::Text) |
            ForEach-Object { $_.Current.Name.Trim() })
        ($names -contains $title) -and ($names -contains $artist)
    })
    if ($hits.Count -ne 1) { 'waiting'; exit }
    Invoke-QQButton $hits[0] '^(播放|播放歌曲|Play)$'
}
