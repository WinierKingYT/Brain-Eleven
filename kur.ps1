# Brain-Eleven v2 kurulum ve güncelleme (Windows).
# Notlar kasada kalır; çalışma durumu (~/.brain-eleven/state/) ve kod reposu ayrıdır.
#   .\kur.ps1 -Kasa "C:\Yol\Brain-Eleven-Kasa"
#   .\kur.ps1 -Kasa "C:\Yol\Brain-Eleven-Kasa" -Guncelle
#   .\kur.ps1 -Kasa "C:\Yol\Brain-Eleven-Kasa" -Codex   (Codex hook'larını ve becerilerini de kurar)
#   .\kur.ps1 -Kasa "C:\Yol\Brain-Eleven-Kasa" -Antigravity   (Antigravity hook'unu da kurar)
# Sonda kısa Türkçe durum özeti (doctor --ozet) ve kalan adımlar yazılır.
param(
    [string]$Kasa,
    [switch]$Guncelle,
    [switch]$Codex,
    [switch]$Antigravity,
    [string]$Dal = 'v2',
    [switch]$PthAtla
)

$ErrorActionPreference = 'Stop'
$repo = $PSScriptRoot

function Calistir {
    param([Parameter(Mandatory)][string]$Exe, [string[]]$ArgList)
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) {
        throw "Komut başarısız oldu ($LASTEXITCODE): $Exe $($ArgList -join ' ')"
    }
}

$pyCheck = python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11+ gerekli. Kurulu 'python' sürümünü kontrol edin."
}

$oncekiPythonPath = $env:PYTHONPATH
$oncekiPyUtf8 = $env:PYTHONUTF8
$env:PYTHONPATH = if ($oncekiPythonPath) { "$repo$([IO.Path]::PathSeparator)$oncekiPythonPath" } else { $repo }
$env:PYTHONUTF8 = '1'

try {
    if (-not $Kasa) {
        $Kasa = (python -c "import sys; sys.stdout.reconfigure(encoding='utf-8'); from brain_eleven.vault import get_default_vault; print(get_default_vault() or '')") | Select-Object -First 1
        if ($LASTEXITCODE -ne 0) {
            throw "Varsayılan kasa okunamadı."
        }
        if ($Kasa) { $Kasa = $Kasa.Trim() }
    }
    if (-not $Kasa) {
        $Kasa = (Read-Host "Obsidian kasa klasör yolu (ör. C:\Users\$env:USERNAME\Documents\Brain-Eleven-Kasa)").Trim().Trim('"', "'").Trim()
    } else {
        $Kasa = $Kasa.Trim().Trim('"', "'").Trim()
    }
    if (-not $Kasa) {
        throw "Kasa yolu boş bırakılamaz (-Kasa <yol>)."
    }

    if (-not [IO.Path]::IsPathRooted($Kasa)) {
        $Kasa = Join-Path $PWD.ProviderPath $Kasa
    }
    $tamRepo = [IO.Path]::GetFullPath($repo).TrimEnd('\', '/')
    $tamKasa = [IO.Path]::GetFullPath($Kasa).TrimEnd('\', '/')
    if (
        [string]::Equals($tamKasa, $tamRepo, [StringComparison]::OrdinalIgnoreCase) -or
        $tamKasa.StartsWith("$tamRepo\", [StringComparison]::OrdinalIgnoreCase)
    ) {
        throw "Kasa yolu kod reposunun içinde olamaz. Ayrı bir klasör seçin: $tamKasa"
    }

    if ($Guncelle) {
        $degisen = git -C $repo status --porcelain --untracked-files=no
        if ($LASTEXITCODE -ne 0) { throw "git status başarısız oldu." }
        if ($degisen) {
            throw "Kod reposunda izlenen yerel değişiklik var, güncelleme durdu:`n$($degisen -join "`n")"
        }
        $onceki = ((git -C $repo rev-parse HEAD) | Select-Object -First 1).Trim()
        if ($LASTEXITCODE -ne 0 -or -not $onceki) { throw "git rev-parse başarısız oldu." }
        Calistir git @('-C', $repo, 'fetch', 'origin', $Dal)
        $aktifDalRaw = (git -C $repo branch --show-current) | Select-Object -First 1
        $aktifDal = if ($aktifDalRaw) { $aktifDalRaw.Trim() } else { '' }
        if ($aktifDal -ne $Dal) {
            $yerelVar = git -C $repo show-ref --verify --quiet "refs/heads/$Dal"
            if ($LASTEXITCODE -eq 0) {
                Calistir git @('-C', $repo, 'checkout', $Dal)
            } else {
                Calistir git @('-C', $repo, 'checkout', '-B', $Dal, "origin/$Dal")
            }
        }
        Calistir git @('-C', $repo, 'pull', '--ff-only', 'origin', $Dal)
        $yeni = ((git -C $repo rev-parse HEAD) | Select-Object -First 1).Trim()
        Write-Host "Güncellendi ($Dal): $onceki -> $yeni"
        Write-Host "Geri almak için: git -C `"$repo`" checkout $onceki ; & `"$repo\kur.ps1`" -Kasa `"$tamKasa`""
    }

    if (-not $PthAtla) {
        $pthScript = "import pathlib, site, sys, sysconfig; d = pathlib.Path(site.getusersitepackages() if site.ENABLE_USER_SITE else sysconfig.get_path('purelib')); d.mkdir(parents=True, exist_ok=True); p = d / 'brain_eleven.pth'; p.write_text(sys.argv[1] + '\n', encoding='utf-8'); print(p)"
        $pthYol = (python -c $pthScript $tamRepo) | Select-Object -First 1
        if ($LASTEXITCODE -ne 0) { throw "site-packages .pth kaydı yazılamadı." }
        Write-Host "Kayıtlı .pth yolu: $pthYol"
    }

    Calistir python @('-m', 'brain_eleven', 'init-vault', $tamKasa)
    $kurArgs = @('-m', 'brain_eleven', '--vault', $tamKasa, 'install')
    if ($Codex) { $kurArgs += @('--client', 'claude', '--client', 'codex') }
    if ($Antigravity) {
        if (-not $Codex) { $kurArgs += @('--client', 'claude') }
        $kurArgs += @('--client', 'antigravity')
    }
    Calistir python $kurArgs
    Calistir python @('-m', 'brain_eleven', '--vault', $tamKasa, 'sync')
    # doctor: 0 hazır, 1 dikkat gerekiyor (kurulum yine tamam, kalan adımlar özette), 2 hata.
    Write-Host ''
    & python -m brain_eleven --vault $tamKasa doctor --ozet
    if ($LASTEXITCODE -ge 2) {
        throw "Durum kontrolü başarısız oldu ($LASTEXITCODE): doctor --ozet"
    }
}
finally {
    $env:PYTHONPATH = $oncekiPythonPath
    $env:PYTHONUTF8 = $oncekiPyUtf8
}
