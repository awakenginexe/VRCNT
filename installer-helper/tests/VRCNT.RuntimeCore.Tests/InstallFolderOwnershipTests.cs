using VRCNT.RuntimeCore.Migration;
using VRCNT.RuntimeCore.Models;
using VRCNT.RuntimeCore.Paths;
using VRCNT.RuntimeCore.Transactions;
using Xunit;

namespace VRCNT.RuntimeCore.Tests;

[CollectionDefinition("Process environment", DisableParallelization = true)]
public sealed class ProcessEnvironmentCollection;

/// <summary>Runs with LOCALAPPDATA pointed at a temp root, so data on the test machine cannot decide the result.</summary>
[Collection("Process environment")]
public sealed class InstallFolderOwnershipTests : IDisposable
{
    private readonly string _root = Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N"));
    private readonly string? _previousLocalAppData = Environment.GetEnvironmentVariable("LOCALAPPDATA");

    public InstallFolderOwnershipTests()
    {
        Environment.SetEnvironmentVariable("LOCALAPPDATA", Path.Combine(_root, "local-app-data"));
    }

    [Fact]
    public void An_empty_folder_can_be_replaced()
    {
        var installPath = Path.Combine(_root, "picked-empty");
        Directory.CreateDirectory(installPath);

        CreateTransition().ValidateExistingRuntime(installPath);
    }

    [Fact]
    public void A_folder_left_with_only_logs_can_be_replaced()
    {
        var installPath = Path.Combine(_root, "leftovers");
        Write(Path.Combine(installPath, "error.log"), "log");
        Write(Path.Combine(installPath, "process.log"), "log");

        CreateTransition().ValidateExistingRuntime(installPath);
    }

    [Fact]
    public void Old_vrcnt_next_data_does_not_let_setup_replace_a_folder_with_foreign_files()
    {
        Write(Path.Combine(_root, "local-app-data", "VRCNT-NextData", "config.json"), "{}");
        var installPath = Path.Combine(_root, "games");
        Write(Path.Combine(installPath, "notes.txt"), "mine");

        var exception = Assert.Throws<RuntimeInstallException>(() => CreateTransition().ValidateExistingRuntime(installPath));

        Assert.Equal("install_path_foreign", exception.Code);
        Assert.Equal("mine", File.ReadAllText(Path.Combine(installPath, "notes.txt")));
    }

    public void Dispose()
    {
        Environment.SetEnvironmentVariable("LOCALAPPDATA", _previousLocalAppData);
        if (Directory.Exists(_root)) Directory.Delete(_root, true);
    }

    private static LegacyAwareRuntimeStateTransition CreateTransition()
    {
        var paths = new UserDataPathResolver();
        return new LegacyAwareRuntimeStateTransition(new UnverifiedStateTransition(), new LegacyInstallationDetector(paths), paths);
    }

    private static void Write(string path, string content)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, content);
    }

    private sealed class UnverifiedStateTransition : IRuntimeStateTransition
    {
        public void ValidateExistingRuntime(string installPath) => throw new InvalidDataException("runtime.json does not vouch for this folder");
        public void WriteActiveRuntime(string installPath, RuntimeIdentity identity) => throw new NotSupportedException();
    }
}
