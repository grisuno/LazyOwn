rule lazyown_prompt_fence_markers { strings: $a = "UNTRUSTED_DATA-" ascii $b = "[lazytaint]" ascii condition: all of them }
