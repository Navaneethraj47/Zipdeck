# Used by the installer to check its own signature. Prints SIGNED_OK only if the file has a valid
# Authenticode signature (trusted on this PC) from the publisher named in the 2nd argument.
param([string]$Path, [string]$Publisher)
try {
    $sig = Get-AuthenticodeSignature -LiteralPath $Path
    $subject = ""
    if ($sig.SignerCertificate) { $subject = $sig.SignerCertificate.Subject }
    if ($sig.Status -eq "Valid" -and $subject -like "*CN=$Publisher*") {
        Write-Output "SIGNED_OK"
    } else {
        Write-Output ("SIGNED_NO:" + $sig.Status)
    }
} catch {
    Write-Output "SIGNED_NO:error"
}
