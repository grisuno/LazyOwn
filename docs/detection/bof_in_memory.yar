rule LazyOwn_BOF_InMemory_ELF_Staging
{
    meta:
        author = "LazyOwn"
        description = "Detects an in-memory ELF object staged for a Linux BOF loader (RunELF/BlackSandBeacon) rather than dropped on disk."
        capability = "linux_bof"
        authorized_use = "Run only against assets you own or are explicitly authorized to test."
        reference = "docs/capability-matrix.md"
    strings:
        $elf = { 7f 45 4c 46 }
        $memfd = "memfd_create" ascii
        $dlopen = "dlopen" ascii
        $bof = "bof:" ascii nocase
    condition:
        $elf at 0 and 1 of ($memfd, $dlopen, $bof)
}
