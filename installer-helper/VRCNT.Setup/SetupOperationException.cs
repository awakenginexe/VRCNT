namespace VRCNT.Setup;

/// <summary>A setup failure carrying the engine's stable code, so the window can explain it and the log can record it.</summary>
public sealed class SetupOperationException(string code, string message, string? diagnostics = null)
    : InvalidOperationException(message)
{
    public string Code { get; } = code;
    public string? Diagnostics { get; } = diagnostics;
}
