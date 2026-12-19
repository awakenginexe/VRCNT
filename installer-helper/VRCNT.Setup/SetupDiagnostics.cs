using System.IO;

namespace VRCNT.Setup;

internal static class SetupDiagnostics
{
    internal static string DescribeFailure(Exception exception)
    {
        try
        {
            var directory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VRCNTInstaller", "logs");
            Directory.CreateDirectory(directory);
            var path = Path.Combine(directory, $"setup-{DateTime.UtcNow:yyyyMMdd}-{Environment.ProcessId}.log");
            var context = exception is SetupOperationException setup ? $"code={setup.Code}\n{setup.Diagnostics}\n" : string.Empty;
            File.AppendAllText(path, $"[{DateTimeOffset.UtcNow:O}] {context}{exception}\n\n");
            return $"{exception.Message}\n\nLog: {path}";
        }
        catch (Exception) { return exception.Message; }
    }

    /// <summary>Hides the Windows user name when a log is shared.</summary>
    internal static string RedactProfile(string path)
    {
        var profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        return !string.IsNullOrEmpty(profile) && path.StartsWith(profile, StringComparison.OrdinalIgnoreCase)
            ? "%USERPROFILE%" + path[profile.Length..]
            : path;
    }
}
