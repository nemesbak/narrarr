/* oido texto <es|en|pt|it> < pcm (f32le mono 16 kHz): una línea JSON por tramo, [{"text","start","end"}...].
   Usa tinyasr (github.com/dkaraush/tinyasr, Apache 2.0); los modelos van junto al binario. */
#include <stdio.h>
#include <string.h>
#include "tinyasr.h"
int main(int c, char **v) {
  if (c < 3 || strcmp(v[1], "texto")) return 2;
  char base[512], m[600], w[600], e[512]; snprintf(base, 512, "%s", v[0]);
  char *b = strrchr(base, '/'); if (b) b[1] = 0; else strcpy(base, "./");
  snprintf(m, 600, "%sen-es-it-pt.tzf", base); snprintf(w, 600, "%ssilero_vad.onnx", base);
  tinyasr_models *t = tinyasr_load_file(m, w, e, 512); if (!t) { fputs(e, stderr); return 3; }
  tinyasr_file *f = tinyasr_file_new(t, v[2], 0, e, 512); if (!f) { fputs(e, stderr); return 3; }
  static float a[160000]; size_t n; const char *j;
  while ((n = fread(a, 4, 160000, stdin)) > 0) { tinyasr_file_push(f, a, n); while ((j = tinyasr_file_next(f))) puts(j); }
  tinyasr_file_finish(f); while ((j = tinyasr_file_next(f))) puts(j);
  return 0; }
