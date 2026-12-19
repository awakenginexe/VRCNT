using System.Text.RegularExpressions;

namespace VRCNT.RuntimeCore.Migration;

/// <summary>
/// Decides whether setup may replace a folder that runtime.json cannot vouch for.
/// Replacement deletes the old folder after commit, so only folders holding nothing but VRCNT's own files qualify.
/// </summary>
public static class InstallDirectoryOwnership
{
    private static readonly string[] VrcntFiles = ["VRCNT.exe", "VRCNT-backend.exe", "VRCNT.runtime.json", "config.json"];
    private static readonly string[] VrcntDirectories = ["_internal", "frontend", "weights", "logs"];
    private static readonly Regex LogFile = new(@"^[\w.-]+\.log(\.\d+)?$", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    /// <summary>True for an empty folder or one that holds only VRCNT runtime files, logs and legacy user data.</summary>
    public static bool HoldsOnlyVrcntFiles(string installPath)
    {
        foreach (var entry in new DirectoryInfo(installPath).EnumerateFileSystemInfos())
        {
            if (entry.Attributes.HasFlag(FileAttributes.ReparsePoint)) return false;
            var known = entry is DirectoryInfo
                ? VrcntDirectories.Contains(entry.Name, StringComparer.OrdinalIgnoreCase)
                : VrcntFiles.Contains(entry.Name, StringComparer.OrdinalIgnoreCase) || LogFile.IsMatch(entry.Name);
            if (!known) return false;
        }
        return true;
    }
}
