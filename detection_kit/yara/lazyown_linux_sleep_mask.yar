rule LazyOwn_Linux_SleepMask_Marker
{
    meta:
        author = "LazyOwn"
        description = "Detects the LazyOwn native Linux sleep-mask emitter marker in a captured ELF or core."
        technique = "sleep_obfuscation_linux"
        date = "2026-12-24"
    strings:
        $marker = "LZ_SLEEP_MASK_V1" ascii
        $mprotect = "mprotect" ascii
        $nanosleep = "nanosleep" ascii
    condition:
        uint32(0) == 0x464c457f and $marker and 2 of ($mprotect, $nanosleep)
}
