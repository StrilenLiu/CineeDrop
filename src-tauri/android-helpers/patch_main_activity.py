#!/usr/bin/env python3
"""
Patch Tauri v2 Android project:
1. Safe native WindowInsets padding across Android 7-16 (Huawei EMUI 8/9 safe).
2. Incoming Android Share / "Open With" intents (ACTION_SEND, ACTION_SEND_MULTIPLE, ACTION_VIEW)
   into `cacheDir/cineecatch_shared_inbox/` with real display filenames.
3. v0.51.0 Items #10 & #18:
   - Write `res/xml/cinee_file_paths.xml` for AndroidX `FileProvider`.
   - Start an authenticated localhost loopback helper (`127.0.0.1` + random UUID token in
     `cacheDir/cinee_android_bridge.json`) exposing:
       * POST /open-file         -> FileProvider + Intent.ACTION_VIEW (opens ANY received file cleanly!)
       * POST /open-files        -> FileProvider + Intent.ACTION_SEND_MULTIPLE chooser
       * POST /open-folder       -> Opens system Files / Downloads / Gallery or shares folder item
       * POST /export-mediastore -> Exports images/videos straight into MediaStore.Images/Video
                                    (visible IMMEDIATELY in Android Gallery / Photos with ZERO permissions on Android 10-16!)
                                    or MediaStore.Downloads (`Download/CineeCatch` or `Download/CineeDrop`)!
"""
import glob
import os
import re
import sys


def write_file_provider_xml() -> None:
    xml_dir = os.path.join("src-tauri", "gen", "android", "app", "src", "main", "res", "xml")
    os.makedirs(xml_dir, exist_ok=True)
    xml_path = os.path.join(xml_dir, "cinee_file_paths.xml")
    xml_content = """<?xml version="1.0" encoding="utf-8"?>
<paths xmlns:android="http://schemas.android.com/apk/res/android">
    <external-files-path name="ext_files" path="." />
    <external-cache-path name="ext_cache" path="." />
    <files-path name="int_files" path="." />
    <cache-path name="int_cache" path="." />
    <external-path name="ext_storage" path="." />
    <root-path name="root" path="." />
</paths>
"""
    with open(xml_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(xml_content)
    print(f"patch_main_activity: wrote {xml_path}")


def main() -> int:
    write_file_provider_xml()

    candidates = glob.glob(
        os.path.join("src-tauri", "gen", "android", "app", "src", "main", "java", "**", "MainActivity.kt"),
        recursive=True,
    )
    if not candidates:
        print("patch_main_activity: MainActivity.kt not found", file=sys.stderr)
        return 1

    path = candidates[0]
    orig = open(path, "r", encoding="utf-8").read()
    m = re.search(r"^\s*package\s+([a-zA-Z0-9_.]+)", orig, re.MULTILINE)
    pkg = m.group(1) if m else "com.strilen.cineecatch"
    brand_folder = "CineeDrop" if "cineedrop" in pkg.lower() else "CineeCatch"

    patched = f"""package {pkg}

import android.app.DownloadManager
import android.content.ContentValues
import android.content.Intent
import android.content.res.Configuration
import android.graphics.Color
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Parcelable
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.view.View
import android.webkit.MimeTypeMap
import android.webkit.WebView
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import org.json.JSONObject
import java.io.BufferedReader
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStreamReader
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.nio.charset.StandardCharsets
import java.util.UUID

class MainActivity : TauriActivity() {{
  @Volatile
  private var bridgeServer: ServerSocket? = null
  private val bridgeToken: String = UUID.randomUUID().toString()

  override fun onCreate(savedInstanceState: Bundle?) {{
    super.onCreate(savedInstanceState)

    try {{
      WebView.setWebContentsDebuggingEnabled(true)
    }} catch (_: Throwable) {{}}

    try {{
      val isNight = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
      val barBgColor = if (isNight) Color.parseColor("#0B101B") else Color.parseColor("#F4F7FC")
      window.decorView.setBackgroundColor(barBgColor)

      val insetsCtrl = WindowCompat.getInsetsController(window, window.decorView)
      insetsCtrl.isAppearanceLightStatusBars = !isNight
      insetsCtrl.isAppearanceLightNavigationBars = !isNight

      val contentRoot: View? = findViewById(android.R.id.content)
      contentRoot?.let {{ root ->
        root.setBackgroundColor(barBgColor)
        ViewCompat.setOnApplyWindowInsetsListener(root) {{ v, insets ->
          try {{
            val bars = insets.getInsets(
              WindowInsetsCompat.Type.systemBars()
                or WindowInsetsCompat.Type.displayCutout()
                or WindowInsetsCompat.Type.ime()
            )
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
          }} catch (_: Throwable) {{}}
          WindowInsetsCompat.CONSUMED
        }}
        ViewCompat.requestApplyInsets(root)
      }}
    }} catch (_: Throwable) {{}}

    startLocalNativeBridge()
    handleIncomingShareIntent(intent)
  }}

  override fun onDestroy() {{
    try {{
      bridgeServer?.close()
    }} catch (_: Throwable) {{}}
    bridgeServer = null
    super.onDestroy()
  }}

  override fun onNewIntent(intent: Intent) {{
    super.onNewIntent(intent)
    setIntent(intent)
    handleIncomingShareIntent(intent)
  }}

  private fun startLocalNativeBridge() {{
    Thread {{
      try {{
        val server = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
        bridgeServer = server
        val info = JSONObject()
        info.put("port", server.localPort)
        info.put("token", bridgeToken)
        val infoFile = File(cacheDir, "cinee_android_bridge.json")
        infoFile.writeText(info.toString(), StandardCharsets.UTF_8)

        while (!server.isClosed) {{
          val sock = try {{ server.accept() }} catch (_: Throwable) {{ break }}
          Thread {{ handleBridgeClient(sock) }}.start()
        }}
      }} catch (_: Throwable) {{}}
    }}.start()
  }}

  private fun handleBridgeClient(sock: Socket) {{
    sock.use {{ s ->
      try {{
        s.soTimeout = 5000
        val reader = BufferedReader(InputStreamReader(s.getInputStream(), StandardCharsets.UTF_8))
        val requestLine = reader.readLine() ?: return
        val parts = requestLine.split(" ")
        val path = if (parts.size >= 2) parts[1] else "/"
        var contentLength = 0
        var reqToken = ""
        while (true) {{
          val line = reader.readLine() ?: break
          if (line.isEmpty()) break
          val colon = line.indexOf(':')
          if (colon > 0) {{
            val k = line.substring(0, colon).trim().lowercase()
            val v = line.substring(colon + 1).trim()
            if (k == "content-length") contentLength = v.toIntOrNull() ?: 0
            if (k == "x-bridge-token") reqToken = v
          }}
        }}
        if (reqToken != bridgeToken) {{
          writeHttpResponse(s, 403, "Forbidden")
          return
        }}
        val bodyChars = CharArray(contentLength.coerceIn(0, 1024 * 1024))
        var readTotal = 0
        while (readTotal < bodyChars.size) {{
          val n = reader.read(bodyChars, readTotal, bodyChars.size - readTotal)
          if (n <= 0) break
          readTotal += n
        }}
        val bodyStr = String(bodyChars, 0, readTotal)
        val json = if (bodyStr.isNotBlank()) JSONObject(bodyStr) else JSONObject()

        val result: Pair<Int, String> = when (path) {{
          "/open-file" -> handleOpenFile(json.optString("path", ""))
          "/open-files" -> {{
            val arr = json.optJSONArray("paths")
            val list = ArrayList<String>()
            if (arr != null) {{
              for (i in 0 until arr.length()) {{
                val p = arr.optString(i, "")
                if (p.isNotBlank()) list.add(p)
              }}
            }}
            handleOpenMultipleFiles(list)
          }}
          "/open-folder" -> handleOpenFolder(json.optString("path", ""))
          "/export-mediastore" -> handleExportMediaStore(
            json.optString("path", ""),
            json.optString("kind", "photo")
          )
          else -> Pair(404, "Not Found")
        }}
        writeHttpResponse(s, result.first, result.second)
      }} catch (t: Throwable) {{
        try {{ writeHttpResponse(s, 500, t.message ?: "Bridge error") }} catch (_: Throwable) {{}}
      }}
    }}
  }}

  private fun writeHttpResponse(sock: Socket, status: Int, body: String) {{
    val statusText = when (status) {{
      200 -> "OK"
      400 -> "Bad Request"
      403 -> "Forbidden"
      404 -> "Not Found"
      else -> "Internal Server Error"
    }}
    val bodyBytes = body.toByteArray(StandardCharsets.UTF_8)
    val header = "HTTP/1.1 $status $statusText\\r\\nContent-Type: application/json; charset=utf-8\\r\\nContent-Length: ${{bodyBytes.size}}\\r\\nConnection: close\\r\\n\\r\\n"
    val out = sock.getOutputStream()
    out.write(header.toByteArray(StandardCharsets.UTF_8))
    out.write(bodyBytes)
    out.flush()
  }}

  private fun guessMimeType(file: File): String {{
    val ext = file.extension.lowercase()
    if (ext == "apk") return "application/vnd.android.package-archive"
    if (ext == "heic" || ext == "heif") return "image/heic"
    if (ext == "webp") return "image/webp"
    if (ext == "jpg" || ext == "jpeg") return "image/jpeg"
    if (ext == "png") return "image/png"
    if (ext == "gif") return "image/gif"
    if (ext == "mp4" || ext == "m4v") return "video/mp4"
    if (ext == "mov") return "video/quicktime"
    if (ext == "pdf") return "application/pdf"
    if (ext == "zip") return "application/zip"
    if (ext == "txt" || ext == "log" || ext == "md" || ext == "json") return "text/plain"
    return MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) ?: "*/*"
  }}

  private fun toProviderUri(file: File): Uri {{
    return FileProvider.getUriForFile(this, "${{packageName}}.fileprovider", file)
  }}

  private fun handleOpenFile(filePath: String): Pair<Int, String> {{
    val file = File(filePath)
    if (!file.exists()) return Pair(404, "文件不存在或已被移动")
    return try {{
      val uri = toProviderUri(file)
      val mime = guessMimeType(file)
      runOnUiThread {{
        try {{
          val viewIntent = Intent(Intent.ACTION_VIEW).apply {{
            setDataAndType(uri, mime)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
          }}
          if (viewIntent.resolveActivity(packageManager) != null) {{
            startActivity(viewIntent)
          }} else {{
            val chooser = Intent.createChooser(viewIntent, "选择应用打开").apply {{
              addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }}
            startActivity(chooser)
          }}
        }} catch (_: Throwable) {{
          try {{
            val share = Intent(Intent.ACTION_SEND).apply {{
              type = mime
              putExtra(Intent.EXTRA_STREAM, uri)
              addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
              addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }}
            startActivity(Intent.createChooser(share, "打开或分享文件").apply {{
              addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }})
          }} catch (_: Throwable) {{}}
        }}
      }}
      Pair(200, "{{\\"ok\\":true}}")
    }} catch (t: Throwable) {{
      Pair(500, "无法打开文件：${{t.message}}")
    }}
  }}

  private fun handleOpenMultipleFiles(paths: List<String>): Pair<Int, String> {{
    val uris = ArrayList<Uri>()
    for (p in paths) {{
      val f = File(p)
      if (f.exists()) {{
        try {{ uris.add(toProviderUri(f)) }} catch (_: Throwable) {{}}
      }}
    }}
    if (uris.isEmpty()) return Pair(404, "所选文件不存在或已被移动")
    if (uris.size == 1) return handleOpenFile(paths.first())
    runOnUiThread {{
      try {{
        val intent = Intent(Intent.ACTION_SEND_MULTIPLE).apply {{
          type = "*/*"
          putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris)
          addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
          addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }}
        startActivity(Intent.createChooser(intent, "打开或导出多个文件").apply {{
          addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }})
      }} catch (_: Throwable) {{}}
    }}
    return Pair(200, "{{\\"ok\\":true}}")
  }}

  private fun handleOpenFolder(filePath: String): Pair<Int, String> {{
    val target = File(filePath)
    val mime = if (target.isFile) guessMimeType(target) else "*/*"
    runOnUiThread {{
      try {{
        if (mime.startsWith("image/") || mime.startsWith("video/")) {{
          // Open Android Gallery / Photos directly for media saved to Pictures/{brand_folder}
          val gallery = Intent(Intent.ACTION_VIEW).apply {{
            setDataAndType(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, "image/*")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
          }}
          if (gallery.resolveActivity(packageManager) != null) {{
            startActivity(gallery)
            return@runOnUiThread
          }}
        }}
        val dlIntent = Intent(DownloadManager.ACTION_VIEW_DOWNLOADS).apply {{
          addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }}
        if (dlIntent.resolveActivity(packageManager) != null) {{
          startActivity(dlIntent)
          return@runOnUiThread
        }}
        val filesIntent = Intent(Intent.ACTION_VIEW).apply {{
          setDataAndType(Uri.parse("content://com.android.externalstorage.documents/root/primary"), "vnd.android.document/directory")
          addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }}
        startActivity(filesIntent)
      }} catch (_: Throwable) {{
        // Graceful fallback: open the file directly with system chooser so user can view or save anywhere
        if (target.isFile && target.exists()) {{
          handleOpenFile(filePath)
        }}
      }}
    }}
    return Pair(200, "{{\\"ok\\":true}}")
  }}

  private fun handleExportMediaStore(filePath: String, kind: String): Pair<Int, String> {{
    val src = File(filePath)
    if (!src.exists() || !src.isFile) return Pair(404, "源文件不存在")
    val mime = guessMimeType(src)
    val isImg = mime.startsWith("image/")
    val isVid = mime.startsWith("video/")

    return try {{
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {{
        val collection: Uri
        val relDir: String
        if (kind == "photo" && isImg) {{
          collection = MediaStore.Images.Media.EXTERNAL_CONTENT_URI
          relDir = Environment.DIRECTORY_PICTURES + "/{brand_folder}"
        }} else if (kind == "photo" && isVid) {{
          collection = MediaStore.Video.Media.EXTERNAL_CONTENT_URI
          relDir = Environment.DIRECTORY_MOVIES + "/{brand_folder}"
        }} else {{
          collection = MediaStore.Downloads.EXTERNAL_CONTENT_URI
          relDir = Environment.DIRECTORY_DOWNLOADS + "/{brand_folder}"
        }}

        val values = ContentValues().apply {{
          put(MediaStore.MediaColumns.DISPLAY_NAME, src.name)
          put(MediaStore.MediaColumns.MIME_TYPE, if (mime == "*/*") "application/octet-stream" else mime)
          put(MediaStore.MediaColumns.RELATIVE_PATH, relDir)
          put(MediaStore.MediaColumns.IS_PENDING, 1)
        }}
        val itemUri = contentResolver.insert(collection, values)
          ?: return Pair(500, "无法写入系统媒体库")
        try {{
          contentResolver.openOutputStream(itemUri)?.use {{ out ->
            FileInputStream(src).use {{ input ->
              val buf = ByteArray(128 * 1024)
              while (true) {{
                val n = input.read(buf)
                if (n <= 0) break
                out.write(buf, 0, n)
              }}
              out.flush()
            }}
          }}
          val done = ContentValues().apply {{ put(MediaStore.MediaColumns.IS_PENDING, 0) }}
          contentResolver.update(itemUri, done, null, null)
          Pair(200, JSONObject().put("ok", true).put("uri", itemUri.toString()).put("relPath", relDir).toString())
        }} catch (t: Throwable) {{
          try {{ contentResolver.delete(itemUri, null, null) }} catch (_: Throwable) {{}}
          Pair(500, "导出媒体库失败：${{t.message}}")
        }}
      }} else {{
        @Suppress("DEPRECATION")
        val baseDir = if (kind == "photo" && (isImg || isVid)) {{
          Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES)
        }} else {{
          Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
        }}
        val destDir = File(baseDir, "{brand_folder}")
        destDir.mkdirs()
        val destFile = File(destDir, src.name)
        src.copyTo(destFile, overwrite = true)
        MediaScannerConnection.scanFile(this, arrayOf(destFile.absolutePath), arrayOf(mime), null)
        Pair(200, JSONObject().put("ok", true).put("path", destFile.absolutePath).toString())
      }}
    }} catch (t: Throwable) {{
      Pair(500, "导出系统目录失败：${{t.message}}")
    }}
  }}

  @Suppress("DEPRECATION")
  private fun extractSharedUris(intent: Intent?): List<Uri> {{
    if (intent == null) return emptyList()
    val action = intent.action ?: return emptyList()
    val result = LinkedHashSet<Uri>()

    when (action) {{
      Intent.ACTION_SEND -> {{
        val u: Uri? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {{
          intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
        }} else {{
          intent.getParcelableExtra<Parcelable>(Intent.EXTRA_STREAM) as? Uri
        }}
        if (u != null) result.add(u)
      }}
      Intent.ACTION_SEND_MULTIPLE -> {{
        val list: ArrayList<Uri>? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {{
          intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
        }} else {{
          intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM)
        }}
        list?.forEach {{ result.add(it) }}
      }}
      Intent.ACTION_VIEW -> {{
        intent.data?.let {{ result.add(it) }}
      }}
    }}

    intent.clipData?.let {{ clip ->
      for (i in 0 until clip.itemCount) {{
        clip.getItemAt(i)?.uri?.let {{ result.add(it) }}
      }}
    }}

    return result.toList()
  }}

  private fun queryDisplayName(uri: Uri, idx: Int): String {{
    var name: String? = null
    try {{
      contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {{ c ->
        if (c.moveToFirst()) {{
          val col = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
          if (col >= 0) name = c.getString(col)
        }}
      }}
    }} catch (_: Throwable) {{}}

    if (name.isNullOrBlank()) {{
      val seg = uri.lastPathSegment
      if (!seg.isNullOrBlank()) {{
        name = seg.substringAfterLast('/').substringAfterLast(':')
      }}
    }}

    var safe = (name ?: "shared_${{System.currentTimeMillis()}}_${{idx}}")
      .replace(Regex("[\\\\/:*?\\"<>|]"), "_")
      .trim()
    if (safe.isEmpty()) safe = "shared_${{System.currentTimeMillis()}}_${{idx}}"

    if (!safe.contains('.')) {{
      val mime = try {{ contentResolver.getType(uri) }} catch (_: Throwable) {{ null }}
      val ext = mime?.let {{ MimeTypeMap.getSingleton().getExtensionFromMimeType(it) }}
      if (!ext.isNullOrBlank()) {{
        safe = "$safe.$ext"
      }}
    }}
    return safe
  }}

  private fun handleIncomingShareIntent(intent: Intent?) {{
    val uris = extractSharedUris(intent)
    if (uris.isEmpty()) return

    Thread {{
      try {{
        val inboxDir = File(cacheDir, "cineecatch_shared_inbox")
        if (!inboxDir.exists()) inboxDir.mkdirs()

        val usedNames = HashSet<String>()
        for ((idx, uri) in uris.withIndex()) {{
          try {{
            var fname = queryDisplayName(uri, idx)
            if (!usedNames.add(fname.lowercase())) {{
              val dot = fname.lastIndexOf('.')
              fname = if (dot > 0) {{
                "${{fname.substring(0, dot)}}_${{idx + 1}}${{fname.substring(dot)}}"
              }} else {{
                "${{fname}}_${{idx + 1}}"
              }}
              usedNames.add(fname.lowercase())
            }}
            val tmpDest = File(inboxDir, ".tmp_${{System.nanoTime()}}_$fname")
            val finalDest = File(inboxDir, fname)
            contentResolver.openInputStream(uri)?.use {{ input ->
              FileOutputStream(tmpDest).use {{ output ->
                val buf = ByteArray(128 * 1024)
                while (true) {{
                  val n = input.read(buf)
                  if (n <= 0) break
                  output.write(buf, 0, n)
                }}
                output.flush()
              }}
            }}
            if (tmpDest.exists() && tmpDest.length() > 0L) {{
              if (finalDest.exists()) finalDest.delete()
              if (!tmpDest.renameTo(finalDest)) {{
                tmpDest.copyTo(finalDest, overwrite = true)
                tmpDest.delete()
              }}
            }} else {{
              tmpDest.delete()
            }}
          }} catch (_: Throwable) {{}}
        }}
      }} catch (_: Throwable) {{}}
    }}.start()
  }}
}}
"""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(patched)
    print(f"patch_main_activity: patched {path} (package={pkg}, brand={brand_folder})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
