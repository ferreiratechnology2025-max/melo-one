$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$buildRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot "build\backend"))
$repoPrefix = $repoRoot.TrimEnd('\') + '\'
if (-not $buildRoot.StartsWith($repoPrefix, [StringComparison]::OrdinalIgnoreCase)) {
  throw "Diretório de build fora do workspace autorizado."
}

if (Test-Path -LiteralPath $buildRoot) {
  Remove-Item -LiteralPath $buildRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null

$arguments = @(
  "-3.11", "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
  "--name", "melo-one-backend",
  "--distpath", $buildRoot,
  "--workpath", (Join-Path $buildRoot "work"),
  "--specpath", (Join-Path $buildRoot "spec"),
  "--paths", $repoRoot,
  "--add-data", ((Join-Path $repoRoot "data\capabilities_manifest.json") + ";data"),
  "--additional-hooks-dir", (Join-Path $PSScriptRoot "hooks"),
  "--exclude-module", "torch",
  "--exclude-module", "torchvision",
  "--exclude-module", "torchaudio",
  "--exclude-module", "pandas",
  "--exclude-module", "scipy",
  "--exclude-module", "matplotlib",
  "--exclude-module", "numba",
  "--exclude-module", "llvmlite",
  "--exclude-module", "pyarrow",
  "--exclude-module", "pytest",
  "--exclude-module", "transformers",
  "--exclude-module", "timm",
  "--exclude-module", "tensorflow",
  "--exclude-module", "onnxruntime",
  "--exclude-module", "accelerate",
  "--exclude-module", "boto3",
  "--exclude-module", "botocore",
  "--exclude-module", "librosa",
  "--exclude-module", "lxml",
  "--exclude-module", "cv2",
  "--exclude-module", "imageio",
  "--exclude-module", "soundfile",
  "--exclude-module", "pkg_resources",
  "--exclude-module", "setuptools",
  "--collect-data", "edge_tts",
  "--collect-data", "faster_whisper",
  "--collect-data", "av",
  "--collect-binaries", "av",
  "--collect-binaries", "ctranslate2",
  "--hidden-import", "ctranslate2",
  (Join-Path $PSScriptRoot "backend_entry.py")
)
& py @arguments
if ($LASTEXITCODE -ne 0) { throw "PyInstaller falhou com código $LASTEXITCODE." }

$executable = Join-Path $buildRoot "melo-one-backend.exe"
if (-not (Test-Path -LiteralPath $executable)) { throw "Backend empacotado não foi produzido." }
Write-Host "Backend produzido: $executable"
