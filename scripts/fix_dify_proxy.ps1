$ErrorActionPreference = 'Stop'
$difyDocker = 'C:\Users\LENOVO\Desktop\dify-main\dify-main\docker'
$backupStamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$targets = @('nginx\conf.d\default.conf.template', 'nginx\conf.d\default.conf')
$savedFiles = @{}
foreach ($relative in $targets) {
    $targetFile = Join-Path $difyDocker $relative
    $savedFiles[$targetFile] = [IO.File]::ReadAllBytes($targetFile)
    Copy-Item -LiteralPath $targetFile -Destination ($targetFile + '.before-dns-' + $backupStamp + '.bak')
    $proxyText = [IO.File]::ReadAllText($targetFile)
    if (-not $proxyText.Contains('set $dify_api_backend')) {
        $newDirectives = "    # Re-resolve Docker service addresses after container restarts.`n" +
            '    resolver 127.0.0.11 valid=30s ipv6=off;' + "`n" +
            '    resolver_timeout 5s;' + "`n" +
            '    set $dify_api_backend api:5001;' + "`n" +
            '    set $dify_web_backend web:3000;' + "`n"
        $proxyText = $proxyText.Replace('    location /console/api {', $newDirectives + "`n    location /console/api {")
        $proxyText = $proxyText.Replace('proxy_pass http://api:5001;', 'proxy_pass http://$dify_api_backend;')
        $proxyText = $proxyText.Replace('proxy_pass http://web:3000;', 'proxy_pass http://$dify_web_backend;')
        [IO.File]::WriteAllText($targetFile, $proxyText, [Text.UTF8Encoding]::new($false))
    }
}
docker exec docker-nginx-1 nginx -t
if ($LASTEXITCODE -ne 0) {
    foreach ($targetFile in $savedFiles.Keys) { [IO.File]::WriteAllBytes($targetFile, $savedFiles[$targetFile]) }
    throw 'Nginx validation failed. Original files restored.'
}
docker exec docker-nginx-1 nginx -s reload
if ($LASTEXITCODE -ne 0) { throw 'Nginx reload failed. Backups are beside the original files.' }
Write-Output ('Dify proxy DNS refresh enabled. Backup suffix .before-dns-' + $backupStamp + '.bak')
