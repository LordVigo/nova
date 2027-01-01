# Laesst Smartphones im eigenen Netzwerk zu Nova durch, auch wenn sie nur fragen, unter welcher Adresse der PC gerade zu finden ist (agent/nameplate.py).
# Aufgerufen von firewall-handy.cmd mit Administratorrechten.
param([Parameter(Mandatory)][string]$Program, [int]$Port = 8443, [string]$Mode = '')
$ErrorActionPreference = 'Stop'
$name, $search = 'Sprachagent-Handy', 'Sprachagent-Handy-Suche'
Remove-NetFirewallRule -Name $name, $search -ErrorAction SilentlyContinue
if ($Mode -ne 'entfernen') {
  # Ein Verbot geht in Windows immer vor. Es entsteht, wenn die Frage von Windows einmal abgelehnt wurde.
  Get-NetFirewallApplicationFilter -Program $Program -ErrorAction SilentlyContinue | Get-NetFirewallRule |
    Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' -and $_.Enabled -eq 'True' } | Disable-NetFirewallRule
  $same = @{ Direction = 'Inbound'; Action = 'Allow'; Program = $Program; RemoteAddress = 'LocalSubnet4'; Profile = 'Any'; EdgeTraversalPolicy = 'Block' }
  New-NetFirewallRule -Name $name -DisplayName 'Nova (Handy im eigenen Netzwerk)' -Protocol TCP -LocalPort $Port @same | Out-Null
  New-NetFirewallRule -Name $search -DisplayName 'Nova (Handy sucht den PC im eigenen Netzwerk)' -Protocol UDP -LocalPort 5353 @same | Out-Null
}
