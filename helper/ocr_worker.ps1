[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
[void][Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
[void][Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
[void][Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($op, $type) {
    $m = $asTaskGeneric.MakeGenericMethod($type)
    $t = $m.Invoke($null, @($op))
    $t.Wait()
    return $t.Result
}

$engine = $null
foreach ($tag in @('zh-Hans-CN', 'zh-Hans', 'en-US')) {
    try {
        $lang = [Windows.Globalization.Language]::new($tag)
        if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            if ($null -ne $engine) { break }
        }
    } catch {}
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}

if ($null -eq $engine) {
    [Console]::Out.WriteLine('NO_ENGINE')
    [Console]::Out.Flush()
    exit 1
}

[Console]::Out.WriteLine('READY:' + $engine.RecognizerLanguage.LanguageTag)
[Console]::Out.Flush()

while ($null -ne ($line = [Console]::In.ReadLine())) {
    $path = $line.Trim()
    if ($path -eq 'EXIT') { break }
    if ([string]::IsNullOrEmpty($path) -or -not (Test-Path -LiteralPath $path)) {
        [Console]::Out.WriteLine('[]')
        [Console]::Out.Flush()
        continue
    }
    $memStream = $null
    $writer = $null
    $bmp = $null
    try {
        # Read file bytes synchronously so OS file handle closes immediately (zero sharing violations)
        $bytes = [System.IO.File]::ReadAllBytes($path)
        $memStream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
        $writer = [Windows.Storage.Streams.DataWriter]::new($memStream.GetOutputStreamAt(0))
        $writer.WriteBytes($bytes)
        [void](Await ($writer.StoreAsync()) ([uint32]))
        [void](Await ($writer.FlushAsync()) ([bool]))
        [void]$writer.DetachStream()
        $memStream.Seek(0)

        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($memStream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])

        $items = @()
        foreach ($l in $res.Lines) {
            $lineWords = @()
            foreach ($w in $l.Words) {
                $r = $w.BoundingRect
                $lineWords += @{
                    text = $w.Text
                    x    = [int][Math]::Round($r.X)
                    y    = [int][Math]::Round($r.Y)
                    w    = [int][Math]::Round($r.Width)
                    h    = [int][Math]::Round($r.Height)
                }
            }
            $items += @{
                line  = $l.Text
                words = $lineWords
            }
        }
        $json = ConvertTo-Json -InputObject $items -Depth 5 -Compress
        if ([string]::IsNullOrEmpty($json)) { $json = '[]' }
        [Console]::Out.WriteLine($json)
    } catch {
        [Console]::Out.WriteLine('[]')
    } finally {
        if ($null -ne $writer) { try { $writer.Dispose() } catch {} }
        if ($null -ne $bmp) { try { $bmp.Dispose() } catch {} }
        if ($null -ne $memStream) { try { $memStream.Dispose() } catch {} }
    }
    [Console]::Out.Flush()
}
