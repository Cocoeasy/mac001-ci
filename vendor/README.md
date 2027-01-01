# GNU mtools build input

Unmodified upstream source distribution: https://ftp.gnu.org/gnu/mtools/mtools-4.0.49.tar.gz

SHA-256: `10cd1111da87bf2400a380c1639a6cba8bfb937a24f9c51f5f88d393ae5f6f76`

The archive includes the original notices and license in `mtools-4.0.49/COPYING`. It is a build-time dependency, not part of the sealed volume. The Mac job reads the archive from its pinned Git revision and verifies it before extraction, avoiding a second network dependency for this tool.
