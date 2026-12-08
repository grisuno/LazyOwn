rule LazyOwn_Diskless_Memfd_Exec
{
    meta:
        author = "LazyOwn"
        description = "Detects diskless execution: memfd_create followed by fexecve/execve of the anonymous file instead of a dropped payload."
        capability = "diskless_staging"
        authorized_use = "Run only against assets you own or are explicitly authorized to test."
        reference = "docs/capability-matrix.md"
    strings:
        $memfd = "memfd_create" ascii
        $fexecve = "fexecve" ascii
        $execve = "execve" ascii
        $libc_memfd = "__memfd_create" ascii
    condition:
        any of ($memfd, $libc_memfd) and any of ($fexecve, $execve)
}
