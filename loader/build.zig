const std = @import("std");

pub fn build(b: *std.Build) void {
    const optimize = b.standardOptimizeOption(.{});
    const target = b.standardTargetOptions(.{ .default_target = .{
        .os_tag = .windows,
        .cpu_arch = .x86_64,
    } });

    const master_dumper_exe = b.addExecutable(.{
        .name = "dump_master_key",
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/dump_master_key.zig"),
            .target = target,
            .optimize = optimize,
        }),
    });
    b.installArtifact(master_dumper_exe);

    const key_dumper_dll = b.addLibrary(.{
        .name = "roze_key_dumper",
        .linkage = .dynamic,
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/roze_key_dumper.zig"),
            .target = target,
            .optimize = optimize,
        }),
    });
    b.installArtifact(key_dumper_dll);
}
