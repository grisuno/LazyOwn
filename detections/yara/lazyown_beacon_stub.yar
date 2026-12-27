rule lazyown_beacon_stub_markers { strings: $a = "LZ_PEB_RDGSBASE" ascii $b = "LZ_ALLOW_VM" ascii condition: any of them }
