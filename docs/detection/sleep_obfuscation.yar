rule LazyOwn_SleepObfuscation_RWX_Image
{
    meta:
        author = "LazyOwn"
        description = "Detects beacon sleep obfuscation: an executable image whose sections are re-protected RWX and encrypted while sleeping."
        capability = "sleep_obfuscation"
        authorized_use = "Run only against assets you own or are explicitly authorized to test."
        reference = "docs/capability-matrix.md"
    strings:
        $sleep = "Sleep" ascii
        $ntprotect = "NtProtectVirtualMemory" ascii
        $virtualprotect = "VirtualProtect" ascii
        $rtlencrypt = "SystemFunction032" ascii
    condition:
        uint16(0) == 0x5a4d and 2 of ($sleep, $ntprotect, $virtualprotect, $rtlencrypt)
}
