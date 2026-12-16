package trivy

import rego.v1

default ignore := false

# Kernel headers only: containers run the host's kernel, so patch the host instead
ignore if input.PkgName == "linux-libc-dev"
