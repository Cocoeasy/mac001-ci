const sha = @import("std").crypto.hash.sha2.Sha256;
export fn digest256(p: [*]const u8, n: usize, out: *[32]u8) void {
    sha.hash(p[0..n], out, .{});
}
