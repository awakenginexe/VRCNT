using VRCNT.RuntimeCore.Models;
using VRCNT.RuntimeCore.Hardware;
using VRCNT.Setup;
using VRCNT.Setup.CommandLine;
using VRCNT.Setup.Localization;
using VRCNT.Setup.Views;
using Xunit;
using System.Xml.Linq;

namespace VRCNT.RuntimeCore.Tests;

public sealed class InstallerViewModelTests
{
    [Fact]
    public async Task Visible_update_preserves_runtime_resolution_and_reports_download_failure()
    {
        var operations = new DeferredProgressOperations();
        var options = SetupCommandLine.Parse(["/UPDATE", "/ARGS", "--resume",
            "--tauri-update-contract-v1", "/passive", "--repair-manager"]);
        var viewModel = CreateViewModel(operations, options, new FixedGpuSelectionPolicy(RuntimeVariant.Cpu));

        var install = viewModel.InstallAsync();
        await operations.ProgressReported.Task;
        Assert.Equal(InstallerPage.Progress, viewModel.CurrentPage);
        Assert.Null(operations.ReceivedOptions!.TargetVariant);
        Assert.Null(operations.ReceivedOptions.InstallPath);
        Assert.Null(operations.ReceivedOptions.InstallerLanguage);
        Assert.Equal(["--resume"], operations.ReceivedOptions.CurrentAppArguments);
        Assert.False(viewModel.CanChooseInstallDirectory);
        Assert.False(viewModel.CanChangeRuntimeSelection);
        Assert.Empty(viewModel.SelectedRuntimeTitle);

        operations.Fail(new InvalidOperationException("Download interrupted."));
        await install;
        Assert.Equal(InstallerPage.Error, viewModel.CurrentPage);
        Assert.Equal("Download interrupted.", viewModel.ErrorDetail);
    }

    [Fact]
    public async Task Visible_update_closes_after_dispatcher_handoff_without_launching_twice()
    {
        var launcher = new RecordingLauncher();
        var viewModel = CreateViewModel(new DeferredProgressOperations { CompleteImmediately = true },
            SetupCommandLine.Parse(["/UPDATE"]), new FixedGpuSelectionPolicy(RuntimeVariant.Cpu), launcher);
        viewModel.LaunchAfterSetup = true;
        var closed = 0;
        viewModel.CloseRequested += (_, _) => closed++;

        await viewModel.InstallAsync();

        Assert.Equal(1, closed);
        Assert.Equal(0, launcher.Count);
    }

    [Fact]
    public async Task Install_binds_actual_transaction_progress_and_error_detail()
    {
        var operations = new DeferredProgressOperations();
        var viewModel = CreateViewModel(operations);

        var install = viewModel.InstallAsync();
        await operations.ProgressReported.Task;

        Assert.Equal(18.75, viewModel.ProgressValue);
        Assert.Equal("runtime.7z", viewModel.ProgressDetail);

        operations.Fail(new InvalidOperationException("Signed release metadata could not be verified."));
        await install;

        Assert.Equal(InstallerPage.Error, viewModel.CurrentPage);
        Assert.Equal("Signed release metadata could not be verified.", viewModel.ErrorDetail);
    }

    [Theory]
    [InlineData("install_path_foreign", "Folder has other files")]
    [InlineData("recovery_required", "Earlier setup was interrupted")]
    [InlineData("insufficient_space", "Not enough space")]
    [InlineData("processes_running", "Close VRCNT first")]
    [InlineData("transaction_failed", "We could not install")]
    public async Task Install_explains_the_failure_the_setup_engine_reported(string code, string expectedBody)
    {
        var operations = new DeferredProgressOperations();
        var viewModel = CreateViewModel(operations);

        var install = viewModel.InstallAsync();
        await operations.ProgressReported.Task;
        operations.Fail(new SetupOperationException(code, "engine detail"));
        await install;

        Assert.Equal(InstallerPage.Error, viewModel.CurrentPage);
        Assert.Equal(expectedBody, viewModel.ErrorBody);
        Assert.Equal("engine detail", viewModel.ErrorDetail);
    }

    [Fact]
    public async Task Install_keeps_phase_progress_determinate_and_records_live_history()
    {
        var operations = new DeferredProgressOperations
        {
            ReportedProgress =
            [
                new InstallProgress(TransactionPhase.Preflight, 0, 0, "Validating replacement paths."),
                new InstallProgress(TransactionPhase.Acquire, 0, 0, "Acquiring resumable runtime archives."),
                new InstallProgress(TransactionPhase.Stage, 0, 0, "Extracting archive into the transaction staging directory."),
            ],
        };
        var viewModel = CreateViewModel(operations);

        var install = viewModel.InstallAsync();
        await operations.ProgressReported.Task;

        Assert.Equal(70, viewModel.ProgressValue);
        Assert.Equal("Extracting archive into the transaction staging directory.", viewModel.ProgressDetail);
        var historyProperty = typeof(InstallerViewModel).GetProperty("ProgressHistory");
        Assert.NotNull(historyProperty);
        var history = Assert.IsAssignableFrom<IEnumerable<string>>(historyProperty!.GetValue(viewModel));
        Assert.Equal(
            [
                "Validating replacement paths.",
                "Acquiring resumable runtime archives.",
                "Extracting archive into the transaction staging directory.",
            ],
            history);

        operations.Fail(new InvalidOperationException("Installation interrupted."));
        await install;
    }

    [Fact]
    public async Task Automatic_launch_respects_the_checkbox_but_completion_launch_always_runs()
    {
        var launcher = new RecordingLauncher();
        var viewModel = CreateViewModel(new DeferredProgressOperations { CompleteImmediately = true }, launcher);
        viewModel.LaunchAfterSetup = false;

        await viewModel.InstallAsync();
        Assert.Equal(0, launcher.Count);

        viewModel.LaunchCommand.Execute(null);
        Assert.Equal(1, launcher.Count);

        var defaultLauncher = new RecordingLauncher();
        var defaultViewModel = CreateViewModel(new DeferredProgressOperations { CompleteImmediately = true }, defaultLauncher);

        await defaultViewModel.InstallAsync();

        Assert.Equal(0, defaultLauncher.Count);

        var automaticLauncher = new RecordingLauncher();
        var automaticViewModel = CreateViewModel(new DeferredProgressOperations { CompleteImmediately = true }, automaticLauncher);
        automaticViewModel.LaunchAfterSetup = true;

        await automaticViewModel.InstallAsync();

        Assert.Equal(1, automaticLauncher.Count);
    }

    [Fact]
    public async Task Completion_launch_closes_setup_after_starting_vrcnt()
    {
        var launcher = new RecordingLauncher();
        var viewModel = CreateViewModel(new DeferredProgressOperations { CompleteImmediately = true }, launcher);
        var closeRequests = 0;
        viewModel.CloseRequested += (_, _) => closeRequests++;

        await viewModel.InstallAsync();
        viewModel.LaunchCommand.Execute(null);

        Assert.Equal(1, launcher.Count);
        Assert.Equal(1, closeRequests);
    }

    [Fact]
    public async Task Install_forwards_the_selected_location_and_defaults_to_manual_launch()
    {
        var operations = new DeferredProgressOperations { CompleteImmediately = true };
        var launcher = new RecordingLauncher();
        var viewModel = CreateViewModel(operations, launcher);
        var installPathProperty = typeof(InstallerViewModel).GetProperty("InstallPath");
        Assert.NotNull(installPathProperty);
        installPathProperty!.SetValue(viewModel, "C:\\VRCNT-Custom");

        Assert.False(viewModel.LaunchAfterSetup);
        await viewModel.InstallAsync();

        Assert.Equal("C:\\VRCNT-Custom", operations.ReceivedOptions!.InstallPath);
        Assert.Equal(0, launcher.Count);
        viewModel.LaunchCommand.Execute(null);
        Assert.Equal("C:\\VRCNT-Custom\\VRCNT.exe", launcher.LastPath);
    }

    [Fact]
    public void Inconclusive_gpu_advice_keeps_cpu_recommended_and_reports_staged_post_download_validation()
    {
        var viewModel = CreateViewModel(new DeferredProgressOperations(), gpuAdvisoryPolicy: new FixedGpuAdvisoryPolicy(GpuAdvisory.Inconclusive));

        Assert.Equal("Recommended", viewModel.CpuStatus);
        Assert.Equal("Requires a compatible NVIDIA GPU", viewModel.CudaStatus);
        Assert.Equal("CUDA is checked locally after download and before VRCNT is replaced.", viewModel.CudaAdvisory);
    }

    [Fact]
    public void Nvidia_detection_marks_cuda_recommended_and_cpu_compatible()
    {
        var viewModel = CreateViewModel(
            new DeferredProgressOperations(),
            new SetupCommandLineOptions(false, false, false, false, false, RuntimeVariant.Cpu, "C:\\VRCNT", null, [], "en"),
            new FixedGpuSelectionPolicy(RuntimeVariant.Cuda));

        Assert.Equal(RuntimeVariant.Cuda, viewModel.SelectedVariant);
        Assert.False(viewModel.IsCpuSelected);
        Assert.True(viewModel.IsCudaSelected);
        Assert.Equal("Compatible", viewModel.CpuStatus);
        Assert.Equal("Recommended", viewModel.CudaStatus);
    }

    [Fact]
    public void Runtime_page_binds_cuda_availability_detection_and_the_deliberate_advanced_override_control()
    {
        var xamlPath = Path.Combine(AppContext.BaseDirectory, "Views", "MainWindow.xaml");
        var xaml = File.ReadAllText(xamlPath);

        Assert.Contains("IsEnabled=\"{Binding CanSelectCudaRadio}\"", xaml, StringComparison.Ordinal);
        Assert.Contains("Command=\"{Binding EnableAdvancedCudaOverrideCommand}\"", xaml, StringComparison.Ordinal);
        Assert.Contains("Text=\"{Binding GpuDetectionState}\"", xaml, StringComparison.Ordinal);
        Assert.Contains("Text=\"{Binding AdvancedCudaWarning}\"", xaml, StringComparison.Ordinal);
    }

    [Fact]
    public void Progress_value_binding_is_one_way_for_the_read_only_view_model_property()
    {
        var xamlPath = Path.Combine(AppContext.BaseDirectory, "Views", "MainWindow.xaml");
        var xaml = XDocument.Load(xamlPath);
        XNamespace presentation = "http://schemas.microsoft.com/winfx/2006/xaml/presentation";

        var progressBar = xaml.Descendants(presentation + "ProgressBar").Single();

        Assert.Equal("{Binding ProgressValue, Mode=OneWay}", progressBar.Attribute("Value")?.Value);
        Assert.Equal("{Binding IsProgressIndeterminate}", progressBar.Attribute("IsIndeterminate")?.Value);
        var progressHistory = xaml.Descendants(presentation + "ItemsControl").Single();
        Assert.Equal("{Binding ProgressHistory}", progressHistory.Attribute("ItemsSource")?.Value);
    }

    [Fact]
    public void Installer_options_expose_a_browseable_install_location_and_a_visible_completion_launch_action()
    {
        var xamlPath = Path.Combine(AppContext.BaseDirectory, "Views", "MainWindow.xaml");
        var xaml = XDocument.Load(xamlPath);
        XNamespace presentation = "http://schemas.microsoft.com/winfx/2006/xaml/presentation";
        XNamespace x = "http://schemas.microsoft.com/winfx/2006/xaml";

        var installPath = xaml.Descendants(presentation + "TextBox").Single();
        Assert.Equal("{Binding InstallPath, UpdateSourceTrigger=PropertyChanged}", installPath.Attribute("Text")?.Value);
        var browse = xaml.Descendants(presentation + "Button").Single(button => button.Attribute("Command")?.Value == "{Binding BrowseInstallDirectoryCommand}");
        Assert.Equal("{Binding BrowseInstallDirectoryText}", browse.Attribute("Content")?.Value);
        var autoLaunch = xaml.Descendants(presentation + "CheckBox").Single(checkBox => checkBox.Attribute("IsChecked")?.Value == "{Binding LaunchAfterSetup}");
        var switchTrigger = autoLaunch.Descendants(presentation + "DataTrigger").Single(trigger => trigger.Attribute("Binding")?.Value == "{Binding IsSwitch}" && trigger.Attribute("Value")?.Value == "True");
        Assert.Equal("Collapsed", switchTrigger.Descendants(presentation + "Setter").Single().Attribute("Value")?.Value);

        var complete = xaml.Descendants(presentation + "StackPanel").Single(panel => panel.Attribute(x + "Name")?.Value == "Complete");
        var launch = complete.Descendants(presentation + "Button").Single();
        Assert.Equal("{Binding LaunchVrcntText}", launch.Attribute("Content")?.Value);
        Assert.Equal("{Binding LaunchCommand}", launch.Attribute("Command")?.Value);
    }

    [Fact]
    public void Installer_options_keep_secondary_copy_and_the_auto_launch_checkbox_readable()
    {
        var appXamlPath = Path.Combine(AppContext.BaseDirectory, "App.xaml");
        var appXaml = XDocument.Load(appXamlPath);
        XNamespace presentation = "http://schemas.microsoft.com/winfx/2006/xaml/presentation";
        XNamespace x = "http://schemas.microsoft.com/winfx/2006/xaml";

        var dimText = appXaml.Descendants(presentation + "SolidColorBrush").Single(brush => brush.Attribute(x + "Key")?.Value == "InstallerTextDimBrush");
        Assert.Equal("#AEBBD0", dimText.Attribute("Color")?.Value);

        var windowXamlPath = Path.Combine(AppContext.BaseDirectory, "Views", "MainWindow.xaml");
        var windowXaml = XDocument.Load(windowXamlPath);
        var autoLaunch = windowXaml.Descendants(presentation + "CheckBox").Single(checkBox => checkBox.Attribute("IsChecked")?.Value == "{Binding LaunchAfterSetup}");
        var style = autoLaunch.Element(presentation + "CheckBox.Style")?.Element(presentation + "Style");
        Assert.Equal("{StaticResource {x:Type CheckBox}}", style?.Attribute("BasedOn")?.Value);
    }

    [Fact]
    public void Installer_pages_use_a_reduced_motion_safe_transition_style()
    {
        var xamlPath = Path.Combine(AppContext.BaseDirectory, "Views", "MainWindow.xaml");
        var xaml = XDocument.Load(xamlPath);
        XNamespace presentation = "http://schemas.microsoft.com/winfx/2006/xaml/presentation";
        XNamespace x = "http://schemas.microsoft.com/winfx/2006/xaml";

        var transitionStyle = xaml.Descendants(presentation + "Style").Single(style => style.Attribute(x + "Key")?.Value == "InstallerPageTransitionStyle");
        var transition = transitionStyle.Descendants(presentation + "MultiDataTrigger").Single();
        var conditions = transition.Descendants(presentation + "Condition").ToArray();
        Assert.Contains(conditions, condition => condition.Attribute("Binding")?.Value == "{Binding RelativeSource={RelativeSource Self}, Path=Visibility}" && condition.Attribute("Value")?.Value == "Visible");
        Assert.Contains(conditions, condition => condition.Attribute("Binding")?.Value == "{Binding DataContext.UseReducedMotion, RelativeSource={RelativeSource Self}}" && condition.Attribute("Value")?.Value == "False");
        Assert.Equal(2, transition.Descendants(presentation + "DoubleAnimation").Count());
    }

    [Fact]
    public void Indeterminate_progress_animation_is_disabled_when_reduced_motion_is_requested()
    {
        var appXamlPath = Path.Combine(AppContext.BaseDirectory, "App.xaml");
        var appXaml = XDocument.Load(appXamlPath);
        XNamespace presentation = "http://schemas.microsoft.com/winfx/2006/xaml/presentation";
        XNamespace x = "http://schemas.microsoft.com/winfx/2006/xaml";

        var storyboard = appXaml.Descendants(presentation + "BeginStoryboard")
            .Single(element => element.Attribute(x + "Name")?.Value == "IndeterminateStoryboard");
        var trigger = storyboard.Ancestors(presentation + "MultiDataTrigger").Single();
        var conditions = trigger.Descendants(presentation + "Condition").ToArray();

        Assert.Contains(conditions, condition => condition.Attribute("Binding")?.Value == "{Binding RelativeSource={RelativeSource Self}, Path=IsIndeterminate}" && condition.Attribute("Value")?.Value == "True");
        Assert.Contains(conditions, condition => condition.Attribute("Binding")?.Value == "{Binding DataContext.UseReducedMotion, RelativeSource={RelativeSource Self}}" && condition.Attribute("Value")?.Value == "False");
    }

    [Fact]
    public void Completion_status_uses_localized_view_model_text()
    {
        var viewModel = CreateViewModel(new DeferredProgressOperations());
        Assert.Equal("Active", viewModel.ActiveStatusText);

        var xamlPath = Path.Combine(AppContext.BaseDirectory, "Views", "MainWindow.xaml");
        var xaml = XDocument.Load(xamlPath);
        XNamespace presentation = "http://schemas.microsoft.com/winfx/2006/xaml/presentation";
        Assert.Contains(
            xaml.Descendants(presentation + "TextBlock"),
            element => element.Attribute("Text")?.Value == "{Binding ActiveStatusText}");
    }

    [Theory]
    [InlineData(RuntimeVariant.Cpu, RuntimeVariant.Cuda)]
    [InlineData(RuntimeVariant.Cuda, RuntimeVariant.Cpu)]
    public async Task Switch_mode_keeps_the_confirmed_target_when_gpu_recommendation_disagrees(RuntimeVariant target, RuntimeVariant recommended)
    {
        var operations = new DeferredProgressOperations { CompleteImmediately = true };
        var options = SetupCommandLine.Parse(["--switch", "--variant", target == RuntimeVariant.Cuda ? "cuda" : "cpu"]);
        var launcher = new RecordingLauncher();
        var viewModel = CreateViewModel(operations, options, new FixedGpuSelectionPolicy(recommended), launcher);
        var closed = false;
        viewModel.CloseRequested += (_, _) => closed = true;

        Assert.Equal(target, viewModel.SelectedVariant);
        await viewModel.InstallAsync();

        Assert.Equal(target, operations.ReceivedOptions!.Variant);
        Assert.Equal(0, launcher.Count); // The transaction already launched and verified VRCNT.
        Assert.True(closed);
    }

    [Fact]
    public async Task Switch_mode_begins_installation_without_a_manual_install_command()
    {
        var operations = new DeferredProgressOperations();
        var options = SetupCommandLine.Parse(["--switch", "--variant", "cpu", "--install-path", "C:\\VRCNT"]);
        var viewModel = CreateViewModel(operations, options, new FixedGpuSelectionPolicy(RuntimeVariant.Cuda));

        var installation = viewModel.BeginSwitchAsync();
        await operations.ProgressReported.Task;

        Assert.Equal(InstallerPage.Progress, viewModel.CurrentPage);
        Assert.True(operations.ReceivedOptions!.IsSwitch);
        Assert.Equal(RuntimeVariant.Cpu, operations.ReceivedOptions.TargetVariant);

        operations.Fail(new InvalidOperationException("Test runtime switch completion."));
        await installation;
    }

    [Fact]
    public async Task Failed_switch_offers_close_instead_of_retrying_a_consumed_handoff()
    {
        var operations = new DeferredProgressOperations();
        var options = SetupCommandLine.Parse(["--switch", "--variant", "cpu", "--install-path", "C:\\VRCNT"]);
        var viewModel = CreateViewModel(operations, options, new FixedGpuSelectionPolicy(RuntimeVariant.Cuda));
        var closeRequested = false;
        viewModel.CloseRequested += (_, _) => closeRequested = true;

        var installation = viewModel.BeginSwitchAsync();
        await operations.ProgressReported.Task;
        operations.Fail(new InvalidOperationException("Switch failed before shutdown."));
        await installation;

        Assert.Equal("Close and return to VRCNT", viewModel.ErrorActionText);
        viewModel.ErrorActionCommand.Execute(null);
        Assert.True(closeRequested);
        Assert.Equal(InstallerPage.Error, viewModel.CurrentPage);
    }

    [Fact]
    public async Task Real_byte_progress_maps_correctly_to_percentage_and_formats_transfer_size()
    {
        var operations = new DeferredProgressOperations
        {
            ReportedProgress =
            [
                new InstallProgress(TransactionPhase.Acquire, 500, 1000, "package.7z"),
            ],
        };
        var viewModel = CreateViewModel(operations);
        var install = viewModel.InstallAsync();
        await operations.ProgressReported.Task;

        Assert.False(viewModel.IsProgressIndeterminate);
        Assert.Equal(32.5, viewModel.ProgressValue);
        Assert.Equal("32%", viewModel.ProgressPercentText);
        Assert.Equal("500 B / 1000 B", viewModel.TransferSizeText);
        Assert.True(viewModel.HasTransferSize);
        Assert.Equal("package.7z", viewModel.CurrentArchiveText);
        Assert.True(viewModel.HasCurrentArchive);

        operations.Fail(new InvalidOperationException("Done."));
        await install;
    }

    [Fact]
    public async Task Unknown_totals_use_indeterminate_state()
    {
        var operations = new DeferredProgressOperations
        {
            ReportedProgress =
            [
                new InstallProgress(TransactionPhase.Acquire, 0, 0, "Acquiring package metadata."),
            ],
        };
        var viewModel = CreateViewModel(operations);
        var install = viewModel.InstallAsync();
        await operations.ProgressReported.Task;

        Assert.True(viewModel.IsProgressIndeterminate);
        Assert.Equal(string.Empty, viewModel.TransferSizeText);
        Assert.False(viewModel.HasTransferSize);

        operations.Fail(new InvalidOperationException("Done."));
        await install;
    }

    private static InstallerViewModel CreateViewModel(DeferredProgressOperations operations, IApplicationLauncher? launcher = null, IGpuAdvisoryPolicy? gpuAdvisoryPolicy = null)
        => CreateViewModel(operations, new SetupCommandLineOptions(false, false, false, false, false, RuntimeVariant.Cpu, "C:\\VRCNT", null, [], "en"), new FixedGpuSelectionPolicy(RuntimeVariant.Cpu), launcher, gpuAdvisoryPolicy);

    private static InstallerViewModel CreateViewModel(DeferredProgressOperations operations, SetupCommandLineOptions options, IGpuSelectionPolicy gpuSelectionPolicy, IApplicationLauncher? launcher = null, IGpuAdvisoryPolicy? gpuAdvisoryPolicy = null)
    {
        var languages = new[] { new InstallerLanguage("en", "English"), new InstallerLanguage("th", "ไทย") };
        var translations = languages.ToDictionary(
            language => language.Id,
            _ => (IReadOnlyDictionary<string, string>)new Dictionary<string, string>
            {
                ["app_name"] = "VRCNT", ["welcome_title"] = "Welcome", ["welcome_body"] = "Body", ["continue"] = "Continue", ["back"] = "Back",
                ["language_title"] = "Language", ["language_body"] = "Language body", ["runtime_title"] = "Runtime", ["runtime_body"] = "Runtime body",
                ["cpu_title"] = "CPU", ["cpu_body"] = "CPU body", ["cpu_size"] = "1 GB", ["cpu_time"] = "5 min", ["cuda_title"] = "CUDA", ["cuda_body"] = "CUDA body", ["cuda_size"] = "2 GB", ["cuda_time"] = "10 min",
                ["recommended"] = "Recommended", ["compatible"] = "Compatible", ["cuda_requires_nvidia"] = "Requires a compatible NVIDIA GPU", ["cuda_advisory_inconclusive"] = "CUDA is checked locally after download and before VRCNT is replaced.", ["gpu_detection_nvidia"] = "NVIDIA GPU detected.", ["gpu_detection_no_nvidia"] = "No NVIDIA GPU detected.", ["gpu_detection_inconclusive"] = "GPU detection is inconclusive.", ["cuda_advanced_warning"] = "CUDA is not verified before download.", ["cuda_advanced_override"] = "I understand and enable CUDA",
                ["install_size"] = "Install size", ["install_time"] = "Install time", ["options_title"] = "Options", ["options_body"] = "Options body", ["install_location"] = "Install location", ["browse_install_directory"] = "Browse...", ["launch_after_setup"] = "Launch VRCNT when setup finishes", ["launch_vrcnt"] = "Launch VRCNT", ["install"] = "Install",
                ["progress_title"] = "Installing", ["progress_body"] = "Please wait", ["error_title"] = "Error", ["error_body"] = "We could not install",
                ["error_install_path_foreign"] = "Folder has other files", ["error_recovery_required"] = "Earlier setup was interrupted", ["error_insufficient_space"] = "Not enough space", ["error_processes_running"] = "Close VRCNT first", ["retry"] = "Retry", ["close_return_to_vrcnt"] = "Close and return to VRCNT", ["complete_title"] = "Complete", ["complete_body"] = "Done", ["close"] = "Close",
                ["activity_history"] = "Activity history", ["phase_preparing"] = "Preparing installation", ["phase_downloading"] = "Downloading packages", ["phase_verifying"] = "Verifying packages", ["phase_extracting"] = "Extracting files", ["phase_installing"] = "Applying runtime update", ["phase_finalizing"] = "Finalizing installation", ["installed_edition"] = "Installed edition", ["active_status"] = "Active",
            }, StringComparer.Ordinal);
        return new InstallerViewModel(operations, options, InstallerLocalizer.FromCatalog(languages, translations), launcher, gpuAdvisoryPolicy, gpuSelectionPolicy: gpuSelectionPolicy);
    }

    private sealed class DeferredProgressOperations : ISetupCommandOperations
    {
        private readonly TaskCompletionSource _completion = new();
        public TaskCompletionSource ProgressReported { get; } = new();
        public bool CompleteImmediately { get; init; }
        public IReadOnlyList<InstallProgress> ReportedProgress { get; init; } = [new InstallProgress(TransactionPhase.Acquire, 250, 1000, "runtime.7z")];
        public SetupCommandLineOptions? ReceivedOptions { get; private set; }

        public Task ExecuteRuntimeAsync(SetupCommandLineOptions options, IProgress<InstallProgress>? progress, CancellationToken cancellationToken)
        {
            ReceivedOptions = options;
            foreach (var item in ReportedProgress) progress?.Report(item);
            ProgressReported.TrySetResult();
            return CompleteImmediately ? Task.CompletedTask : _completion.Task;
        }

        public Task ExecuteRepairManagerAsync(SetupCommandLineOptions options, CancellationToken cancellationToken) => Task.CompletedTask;
        public Task HandoffToCurrentAppAsync(SetupCommandLineOptions options, CancellationToken cancellationToken) => Task.CompletedTask;
        public void Fail(Exception exception) => _completion.TrySetException(exception);
    }

    private sealed class RecordingLauncher : IApplicationLauncher
    {
        public int Count { get; private set; }
        public string? LastPath { get; private set; }
        public void Launch(string executablePath)
        {
            Count++;
            LastPath = executablePath;
        }
    }

    private sealed class FixedGpuAdvisoryPolicy(GpuAdvisory advisory) : IGpuAdvisoryPolicy
    {
        public GpuAdvisory Assess() => advisory;
    }

    private sealed class FixedGpuSelectionPolicy(RuntimeVariant recommendedVariant) : IGpuSelectionPolicy
    {
        public GpuSelectionRecommendation Assess() => new(
            recommendedVariant,
            recommendedVariant == RuntimeVariant.Cuda,
            recommendedVariant != RuntimeVariant.Cuda,
            new GpuDetectionResult(
                recommendedVariant == RuntimeVariant.Cuda ? GpuDetectionStatus.NvidiaDetected : GpuDetectionStatus.NoNvidiaHardware,
                null,
                null,
                "fixture"));
    }
}
