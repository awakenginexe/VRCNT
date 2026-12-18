using VRCNT.RuntimeCore.Models;
using VRCNT.RuntimeCore.Paths;
using VRCNT.RuntimeCore.Transactions;

namespace VRCNT.RuntimeCore.Migration;

/// <summary>
/// Lets setup replace a folder runtime.json cannot vouch for only when it is a marker-less legacy install
/// or holds nothing but VRCNT's own files (an empty folder, a runtime whose state file was lost, leftover logs).
/// </summary>
public sealed class LegacyAwareRuntimeStateTransition(
    IRuntimeStateTransition authenticatedTransition,
    LegacyInstallationDetector legacyDetector,
    UserDataPathResolver pathResolver) : IRuntimeStateTransition
{
    public void ValidateExistingRuntime(string installPath)
    {
        try
        {
            authenticatedTransition.ValidateExistingRuntime(installPath);
        }
        catch (InvalidDataException) when (legacyDetector.Detect(pathResolver.Resolve(installPath)).RequiresMigration)
        {
            // A marker-less pre-5.15 installation is migrated after its user data is preserved.
        }
        catch (InvalidDataException) when (InstallDirectoryOwnership.HoldsOnlyVrcntFiles(installPath))
        {
            // Nothing but VRCNT files: config, weights and logs are preserved before the replacement.
        }
        catch (InvalidDataException exception)
        {
            throw new RuntimeInstallException(
                "install_path_foreign",
                "The install folder contains files that are not part of VRCNT, so setup will not replace it.",
                exception);
        }
    }

    public void WriteActiveRuntime(string installPath, RuntimeIdentity identity) =>
        authenticatedTransition.WriteActiveRuntime(installPath, identity);
}
