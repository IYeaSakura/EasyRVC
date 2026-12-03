# Push EasyRVC with GitHub as the primary remote.
# If GitHub is unreachable, fall back to the Gitee mirror.
$ErrorActionPreference = "Continue"

git push origin main
if ($LASTEXITCODE -eq 0) {
    Write-Host "Pushed to GitHub (origin)."
    exit 0
}

Write-Warning "GitHub push failed; falling back to Gitee (gitee)."
git push gitee main
if ($LASTEXITCODE -eq 0) {
    Write-Host "Pushed to Gitee (gitee). GitHub is still behind."
    exit 0
}

Write-Error "Both GitHub and Gitee pushes failed."
exit 1
