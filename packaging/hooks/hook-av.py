from PyInstaller.utils.hooks import collect_data_files, collect_delvewheel_libs_directory, collect_dynamic_libs


hiddenimports = [
    "av._core",
    "av.logging",
    "av.about",
    "av.audio.codeccontext",
    "av.audio.fifo",
    "av.audio.format",
    "av.audio.frame",
    "av.audio.layout",
    "av.audio.resampler",
    "av.audio.stream",
    "av.container",
    "av.error",
]
datas = collect_data_files("av", includes=["*.pxd", "*.pyi"])
_av_datas, _av_binaries = collect_delvewheel_libs_directory("av")
datas += _av_datas
binaries = collect_dynamic_libs("av") + _av_binaries
