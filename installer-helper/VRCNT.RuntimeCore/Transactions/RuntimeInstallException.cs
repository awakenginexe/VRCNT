namespace VRCNT.RuntimeCore.Transactions;

/// <summary>An install failure with a stable code that setup can explain to the user.</summary>
public sealed class RuntimeInstallException(string code, string message, Exception? innerException = null)
    : Exception(message, innerException)
{
    public string Code { get; } = code;
}
