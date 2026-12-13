using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Diagnostics;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using System.Globalization;
using System.Web.Script.Serialization;

namespace Bunivera.DossierProcessor
{
    internal sealed class Program
    {
        private static int Main(string[] args)
        {
            try
            {
                var options = Options.Parse(args);
                Agent.Run(options);
                return 0;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(ex.Message);
                return 1;
            }
        }
    }

    internal sealed class Options
    {
        public const string GeminiDefaultModel = "gemini-2.5-flash-lite";

        public string InputPath { get; set; }
        public string OutputRoot { get; set; }
        public bool IncludeStructuredData { get; set; }
        public string Provider { get; set; }
        public string ApiKey { get; set; }
        public static Options Parse(string[] args)
        {
            if (args == null || args.Length == 0)
            {
                throw new InvalidOperationException("Usage: BuniveraDossierProcessor.exe --input <dossier> [--output <dossier>] [--include-structured]");
            }

            var options = new Options
            {
                OutputRoot = Path.Combine(Directory.GetCurrentDirectory(), "outputs"),
                Provider = "gemini",
                ApiKey = Environment.GetEnvironmentVariable("GEMINI_API_KEY")
            };

            for (var i = 0; i < args.Length; i++)
            {
                var arg = args[i];
                switch (arg)
                {
                    case "--input":
                    case "-i":
                        options.InputPath = args[++i];
                        break;
                    case "--output":
                    case "-o":
                        options.OutputRoot = args[++i];
                        break;
                    case "--include-structured":
                        options.IncludeStructuredData = true;
                        break;
                    case "--provider":
                        options.Provider = args[++i];
                        break;
                    case "--api-key":
                        options.ApiKey = args[++i];
                        break;
                }
            }

            if (string.IsNullOrWhiteSpace(options.InputPath))
            {
                throw new InvalidOperationException("Le parametre --input est obligatoire.");
            }

            return options;
        }
    }

    internal sealed class PdfObject
    {
        public string Id;
        public string RawBody;
        public string DictionaryText;
        public byte[] StreamBytes;
        public byte[] DecodedStream;
    }

    internal sealed class PdfData
    {
        public Dictionary<string, PdfObject> Objects = new Dictionary<string, PdfObject>();
        public List<string> Order = new List<string>();
    }

    internal sealed class CMap
    {
        public Dictionary<string, string> Map = new Dictionary<string, string>();
        public int CodeUnitHexLength = 2;
    }

    internal sealed class ExtractedContent
    {
        public int PageCount;
        public List<string> PageTexts = new List<string>();
        public List<string> CleanLines = new List<string>();
        public string FullText = string.Empty;
    }

    internal sealed class DocumentRecord
    {
        public string name;
        public string path;
        public string extension;
        public string type_document;
        public string confiance_type;
        public int page_count;
        public string preview;
        public string full_text;
        public List<string> clean_lines = new List<string>();
    }

    internal sealed class FieldValue
    {
        public string value;
        public string source;
        public string evidence;
        public string confidence;
    }

    internal sealed class Snippet
    {
        public string text;
        public string source;
    }

    internal sealed class DocumentSource
    {
        public string nom;
        public string chemin;
        public string type_document;
        public string confiance_type;
        public int nb_pages;
    }

    internal sealed class AnalysisResult
    {
        public string project_name;
        public string input_folder;
        public string output_folder;
        public string identite_path;
        public string synthese_path;
        public string provider;
        public string model;
        public DossierSchema schema;
    }

    internal sealed class DossierSchema
    {
        public string dossier;
        public List<DocumentSource> documents_sources = new List<DocumentSource>();
        public List<string> type_document_detecte = new List<string>();
        public Dictionary<string, object> identite_projet = new Dictionary<string, object>();
        public Dictionary<string, FieldValue> informations_generales = new Dictionary<string, FieldValue>();
        public Dictionary<string, FieldValue> intervenants_principaux = new Dictionary<string, FieldValue>();
        public Dictionary<string, FieldValue> calendrier_validite = new Dictionary<string, FieldValue>();
        public Dictionary<string, FieldValue> conditions_contractuelles_majeures = new Dictionary<string, FieldValue>();
        public Dictionary<string, List<Snippet>> dispositions_generales_coordination = new Dictionary<string, List<Snippet>>();
        public Dictionary<string, List<Snippet>> plomberie_sanitaire_ecs = new Dictionary<string, List<Snippet>>();
        public Dictionary<string, List<Snippet>> genie_climatique = new Dictionary<string, List<Snippet>>();
        public Dictionary<string, List<Snippet>> protection_incendie_desenfumage = new Dictionary<string, List<Snippet>>();
        public Dictionary<string, List<Snippet>> equipements_pompage_specifiques = new Dictionary<string, List<Snippet>>();
        public Dictionary<string, List<Snippet>> execution_qualite_environnement = new Dictionary<string, List<Snippet>>();
        public Dictionary<string, List<Snippet>> controles_essais_receptions = new Dictionary<string, List<Snippet>>();
        public List<string> points_cles = new List<string>();
        public List<string> points_de_vigilance = new List<string>();
        public List<string> champs_non_trouves = new List<string>();
        public List<string> zones_d_ambiguite = new List<string>();
    }

    internal static class Agent
    {
        private static readonly Encoding Latin1 = Encoding.GetEncoding(28591);

        public static void Run(Options options)
        {
            var input = Path.GetFullPath(options.InputPath);
            var outputRoot = Path.GetFullPath(options.OutputRoot);
            Directory.CreateDirectory(outputRoot);

            if (!Directory.Exists(input))
            {
                throw new InvalidOperationException("L'entree principale doit etre un dossier de projet.");
            }

            var targetFolders = new List<string>();
            var hasFiles = Directory.GetFiles(input).Any();
            var subdirs = Directory.GetDirectories(input).OrderBy(x => x).ToList();

            if (hasFiles)
            {
                targetFolders.Add(input);
            }
            else
            {
                targetFolders.AddRange(subdirs);
            }

            var results = new List<AnalysisResult>();
            foreach (var folder in targetFolders)
            {
                results.Add(AnalyzeFolder(folder, outputRoot, options));
            }

            foreach (var result in results)
            {
                Console.WriteLine(result.project_name);
                Console.WriteLine("  Input    : " + result.input_folder);
                Console.WriteLine("  Output   : " + result.output_folder);
                Console.WriteLine("  Identite : " + result.identite_path);
                Console.WriteLine("  Synthese : " + result.synthese_path);
                Console.WriteLine();
            }
        }

        private static string Normalize(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return string.Empty;
            }

            var decomposed = value.Normalize(NormalizationForm.FormD);
            var builder = new StringBuilder();
            foreach (var c in decomposed)
            {
                if (CharUnicodeInfo.GetUnicodeCategory(c) != UnicodeCategory.NonSpacingMark)
                {
                    builder.Append(char.ToLowerInvariant(c));
                }
            }
            return builder.ToString();
        }

        private static string CleanWhitespace(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return string.Empty;
            }

            var normalized = Regex.Replace(value, @"[\u0000-\u0008\u000B\u000C\u000E-\u001F]", " ");
            normalized = Regex.Replace(normalized, @"[ \t]+", " ");
            normalized = Regex.Replace(normalized, @" *\r?\n *", "\n");
            return normalized.Trim();
        }

        private static string CanonicalFieldKey(string value)
        {
            var normalized = Normalize(CleanWhitespace(value));
            normalized = Regex.Replace(normalized, @"[^a-z0-9]+", " ");
            return Regex.Replace(normalized, @"\s+", " ").Trim();
        }

        private static string Slugify(string value)
        {
            var slug = Regex.Replace(Normalize(value), "[^a-z0-9]+", "-").Trim('-');
            return string.IsNullOrWhiteSpace(slug) ? "dossier" : slug;
        }

        private static string ShiftAsciiBack(string value)
        {
            var chars = value.ToCharArray();
            for (var i = 0; i < chars.Length; i++)
            {
                if (chars[i] >= 35 && chars[i] <= 126)
                {
                    chars[i] = (char)(chars[i] - 3);
                }
            }
            return new string(chars);
        }

        private static int ReadabilityScore(string value)
        {
            var normalized = Normalize(value);
            var score = 0;
            var anchors = new[]
            {
                " consultation ", " projet ", " lot ", " objet ", " surface ", " adresse ", " maitre ",
                " ouvrage ", " travaux ", " offres ", " marche ", " conditions ", " fluides ", " duree ",
                " situation ", " generalites ", " residence ", " immeubles ", " cahier ", " prescriptions "
            };

            foreach (var anchor in anchors)
            {
                if (normalized.Contains(anchor.Trim()))
                {
                    score += 3;
                }
            }

            score += Regex.Matches(normalized, @"\b(le|la|les|de|du|des|et|pour|sur|lot|projet)\b").Count;
            return score;
        }

        private static string RepairShiftedText(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return value;
            }

            var original = CleanWhitespace(value);
            var shifted = CleanWhitespace(ShiftAsciiBack(original));
            return ReadabilityScore(shifted) >= ReadabilityScore(original) + 3 ? shifted : original;
        }

        private static byte[] Inflate(byte[] bytes)
        {
            if (bytes == null || bytes.Length < 6)
            {
                return null;
            }

            foreach (var candidate in new[] { bytes, bytes.Skip(2).Take(bytes.Length - 6).ToArray() })
            {
                try
                {
                    using (var input = new MemoryStream(candidate))
                    using (var deflate = new DeflateStream(input, CompressionMode.Decompress))
                    using (var output = new MemoryStream())
                    {
                        deflate.CopyTo(output);
                        return output.ToArray();
                    }
                }
                catch
                {
                }
            }

            return null;
        }

        private static PdfData ReadPdfObjects(string path)
        {
            var bytes = File.ReadAllBytes(path);
            var raw = Latin1.GetString(bytes);
            var matches = Regex.Matches(raw, @"(?s)(\d+)\s+(\d+)\s+obj(.*?)endobj");
            var data = new PdfData();

            foreach (Match match in matches)
            {
                var objectId = match.Groups[1].Value + " " + match.Groups[2].Value;
                var body = match.Groups[3].Value;
                var dict = body;
                byte[] stream = null;

                var streamIndex = body.IndexOf("stream", StringComparison.Ordinal);
                if (streamIndex >= 0)
                {
                    var endIndex = body.IndexOf("endstream", streamIndex, StringComparison.Ordinal);
                    if (endIndex > streamIndex)
                    {
                        dict = body.Substring(0, streamIndex);
                        var start = streamIndex + 6;
                        if (start < body.Length && body[start] == '\r') start++;
                        if (start < body.Length && body[start] == '\n') start++;
                        var length = endIndex - start;
                        if (length > 0)
                        {
                            stream = Latin1.GetBytes(body.Substring(start, length));
                        }
                    }
                }

                data.Objects[objectId] = new PdfObject
                {
                    Id = objectId,
                    RawBody = body,
                    DictionaryText = dict,
                    StreamBytes = stream
                };
                data.Order.Add(objectId);
            }

            return data;
        }

        private static byte[] DecodePdfStream(PdfData data, string objectId)
        {
            PdfObject obj;
            if (!data.Objects.TryGetValue(objectId, out obj) || obj.StreamBytes == null)
            {
                return null;
            }

            if (obj.DecodedStream != null)
            {
                return obj.DecodedStream;
            }

            var filterMatch = Regex.Match(obj.DictionaryText ?? string.Empty, @"/Filter\s*(\[[^\]]+\]|/\w+)");
            if (!filterMatch.Success)
            {
                obj.DecodedStream = obj.StreamBytes;
                return obj.DecodedStream;
            }

            if (!filterMatch.Value.Contains("FlateDecode"))
            {
                return null;
            }

            obj.DecodedStream = Inflate(obj.StreamBytes);
            return obj.DecodedStream;
        }

        private static string HexToText(string hex)
        {
            var clean = Regex.Replace(hex ?? string.Empty, "[^0-9A-Fa-f]", string.Empty);
            if (string.IsNullOrEmpty(clean))
            {
                return string.Empty;
            }

            if (clean.Length % 4 == 0)
            {
                var builder = new StringBuilder();
                for (var i = 0; i < clean.Length; i += 4)
                {
                    builder.Append((char)Convert.ToInt32(clean.Substring(i, 4), 16));
                }
                return builder.ToString();
            }

            if (clean.Length % 2 == 0)
            {
                var bytes = new byte[clean.Length / 2];
                for (var i = 0; i < clean.Length; i += 2)
                {
                    bytes[i / 2] = Convert.ToByte(clean.Substring(i, 2), 16);
                }
                return Latin1.GetString(bytes);
            }

            return string.Empty;
        }

        private static CMap ReadCMap(PdfData data, string objectId)
        {
            var bytes = DecodePdfStream(data, objectId);
            if (bytes == null)
            {
                return null;
            }

            var text = Latin1.GetString(bytes);
            var cmap = new CMap();

            foreach (Match codeRange in Regex.Matches(text, @"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>"))
            {
                cmap.CodeUnitHexLength = Math.Max(cmap.CodeUnitHexLength, codeRange.Groups[1].Value.Length);
            }

            foreach (Match block in Regex.Matches(text, @"(?s)beginbfchar(.*?)endbfchar"))
            {
                foreach (Match pair in Regex.Matches(block.Groups[1].Value, @"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>"))
                {
                    cmap.Map[pair.Groups[1].Value.ToUpperInvariant()] = HexToText(pair.Groups[2].Value);
                }
            }

            foreach (Match block in Regex.Matches(text, @"(?s)beginbfrange(.*?)endbfrange"))
            {
                foreach (var rawLine in Regex.Split(block.Groups[1].Value, @"\r?\n"))
                {
                    var line = rawLine.Trim();
                    if (line.Length == 0)
                    {
                        continue;
                    }

                    var rangeMatch = Regex.Match(line, @"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>");
                    if (rangeMatch.Success)
                    {
                        var start = Convert.ToInt32(rangeMatch.Groups[1].Value, 16);
                        var end = Convert.ToInt32(rangeMatch.Groups[2].Value, 16);
                        var @base = Convert.ToInt32(rangeMatch.Groups[3].Value, 16);
                        for (var value = start; value <= end; value++)
                        {
                            var key = value.ToString("X" + cmap.CodeUnitHexLength);
                            var unicode = (@base + (value - start)).ToString("X4");
                            cmap.Map[key] = HexToText(unicode);
                        }
                        continue;
                    }

                    var arrayMatch = Regex.Match(line, @"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]");
                    if (arrayMatch.Success)
                    {
                        var start = Convert.ToInt32(arrayMatch.Groups[1].Value, 16);
                        var values = Regex.Matches(arrayMatch.Groups[3].Value, @"<([0-9A-Fa-f]+)>");
                        for (var i = 0; i < values.Count; i++)
                        {
                            var key = (start + i).ToString("X" + cmap.CodeUnitHexLength);
                            cmap.Map[key] = HexToText(values[i].Groups[1].Value);
                        }
                    }
                }
            }

            return cmap;
        }

        private static string DecodeLiteral(string token)
        {
            var content = token.Trim();
            if (content.StartsWith("(") && content.EndsWith(")"))
            {
                content = content.Substring(1, content.Length - 2);
            }

            var builder = new StringBuilder();
            for (var i = 0; i < content.Length; i++)
            {
                var c = content[i];
                if (c != '\\')
                {
                    builder.Append(c);
                    continue;
                }

                if (i + 1 >= content.Length)
                {
                    break;
                }

                i++;
                var escape = content[i];
                switch (escape)
                {
                    case 'n': builder.Append('\n'); break;
                    case 'r': builder.Append('\r'); break;
                    case 't': builder.Append('\t'); break;
                    case 'b': builder.Append('\b'); break;
                    case 'f': builder.Append('\f'); break;
                    case '(':
                    case ')':
                    case '\\':
                        builder.Append(escape);
                        break;
                    default:
                        if (escape >= '0' && escape <= '7')
                        {
                            var octal = new StringBuilder().Append(escape);
                            for (var j = 0; j < 2 && i + 1 < content.Length && content[i + 1] >= '0' && content[i + 1] <= '7'; j++)
                            {
                                i++;
                                octal.Append(content[i]);
                            }
                            builder.Append((char)Convert.ToInt32(octal.ToString(), 8));
                        }
                        else
                        {
                            builder.Append(escape);
                        }
                        break;
                }
            }

            return builder.ToString();
        }

        private static string DecodeHexToken(string token, CMap cmap)
        {
            var hex = Regex.Replace(token.Trim('<', '>'), @"\s+", string.Empty).ToUpperInvariant();
            if (hex.Length == 0)
            {
                return string.Empty;
            }

            if (cmap != null && cmap.Map.Count > 0 && hex.Length % cmap.CodeUnitHexLength == 0)
            {
                var builder = new StringBuilder();
                for (var i = 0; i < hex.Length; i += cmap.CodeUnitHexLength)
                {
                    var chunk = hex.Substring(i, cmap.CodeUnitHexLength);
                    string value;
                    builder.Append(cmap.Map.TryGetValue(chunk, out value) ? value : HexToText(chunk));
                }
                return builder.ToString();
            }

            return HexToText(hex);
        }

        private static string DecodeTextArray(string arrayText, CMap cmap)
        {
            var builder = new StringBuilder();
            foreach (Match token in Regex.Matches(arrayText, @"<[0-9A-Fa-f\s]+>|\((?:\\.|[^\\)])*\)"))
            {
                builder.Append(token.Value.StartsWith("<") ? DecodeHexToken(token.Value, cmap) : DecodeLiteral(token.Value));
            }
            return builder.ToString();
        }

        private static List<string> PageObjectIds(PdfData data)
        {
            return data.Order
                .Where(id => Regex.IsMatch(data.Objects[id].DictionaryText ?? string.Empty, @"/Type\s*/Page\b") &&
                             !Regex.IsMatch(data.Objects[id].DictionaryText ?? string.Empty, @"/Type\s*/Pages\b"))
                .ToList();
        }

        private static IEnumerable<string> ExtractRefs(string text)
        {
            foreach (Match match in Regex.Matches(text ?? string.Empty, @"(\d+)\s+(\d+)\s+R"))
            {
                yield return match.Groups[1].Value + " " + match.Groups[2].Value;
            }
        }

        private static string PageResourcesText(PdfData data, string pageId)
        {
            PdfObject page;
            if (!data.Objects.TryGetValue(pageId, out page))
            {
                return string.Empty;
            }

            var direct = Regex.Match(page.DictionaryText ?? string.Empty, @"(?s)/Resources\s*<<(.*?)>>");
            if (direct.Success)
            {
                return direct.Groups[1].Value;
            }

            var indirect = Regex.Match(page.DictionaryText ?? string.Empty, @"/Resources\s+(\d+)\s+(\d+)\s+R");
            if (indirect.Success)
            {
                var resourceId = indirect.Groups[1].Value + " " + indirect.Groups[2].Value;
                PdfObject resource;
                if (data.Objects.TryGetValue(resourceId, out resource))
                {
                    return resource.RawBody ?? string.Empty;
                }
            }

            return string.Empty;
        }

        private static Dictionary<string, CMap> PageFonts(PdfData data, string pageId)
        {
            var fonts = new Dictionary<string, CMap>();
            var resources = PageResourcesText(data, pageId);
            var fontBlock = Regex.Match(resources, @"(?s)/Font\s*<<(.*?)>>");
            if (!fontBlock.Success)
            {
                return fonts;
            }

            foreach (Match font in Regex.Matches(fontBlock.Groups[1].Value, @"/([A-Za-z0-9]+)\s+(\d+)\s+(\d+)\s+R"))
            {
                var fontName = font.Groups[1].Value;
                var fontObjectId = font.Groups[2].Value + " " + font.Groups[3].Value;
                PdfObject fontObject;
                if (!data.Objects.TryGetValue(fontObjectId, out fontObject))
                {
                    continue;
                }

                var unicode = Regex.Match(fontObject.DictionaryText ?? string.Empty, @"/ToUnicode\s+(\d+)\s+(\d+)\s+R");
                if (unicode.Success)
                {
                    fonts[fontName] = ReadCMap(data, unicode.Groups[1].Value + " " + unicode.Groups[2].Value);
                }
            }

            return fonts;
        }

        private static ExtractedContent ReadPdfText(string path)
        {
            var pdf = ReadPdfObjects(path);
            var content = new ExtractedContent();

            foreach (var pageId in PageObjectIds(pdf))
            {
                PdfObject page = pdf.Objects[pageId];
                var refs = new List<string>();
                var array = Regex.Match(page.DictionaryText ?? string.Empty, @"(?s)/Contents\s*\[(.*?)\]");
                if (array.Success)
                {
                    refs.AddRange(ExtractRefs(array.Groups[1].Value));
                }
                else
                {
                    var single = Regex.Match(page.DictionaryText ?? string.Empty, @"/Contents\s+(\d+)\s+(\d+)\s+R");
                    if (single.Success)
                    {
                        refs.Add(single.Groups[1].Value + " " + single.Groups[2].Value);
                    }
                }

                var fonts = PageFonts(pdf, pageId);
                var pagePieces = new List<string>();
                foreach (var contentRef in refs)
                {
                    var decoded = DecodePdfStream(pdf, contentRef);
                    if (decoded == null)
                    {
                        continue;
                    }

                    var streamText = Latin1.GetString(decoded);
                    string currentFont = null;
                    foreach (var rawLine in Regex.Split(streamText, @"\r?\n"))
                    {
                        var line = rawLine.Trim();
                        if (line.Length == 0)
                        {
                            continue;
                        }

                        var fontMatch = Regex.Match(line, @"/([A-Za-z0-9]+)\s+[-]?\d+(?:\.\d+)?\s+Tf");
                        if (fontMatch.Success)
                        {
                            currentFont = fontMatch.Groups[1].Value;
                        }

                        CMap cmap = null;
                        if (currentFont != null)
                        {
                            fonts.TryGetValue(currentFont, out cmap);
                        }

                        foreach (Match arrayText in Regex.Matches(line, @"\[(.*?)\]\s*TJ"))
                        {
                            var text = RepairShiftedText(CleanWhitespace(DecodeTextArray(arrayText.Groups[1].Value, cmap)));
                            if (text.Length > 0) pagePieces.Add(text);
                        }

                        foreach (Match token in Regex.Matches(line, @"(<[^>]+>|\((?:\\.|[^\\)])*\))\s*Tj"))
                        {
                            var text = token.Groups[1].Value.StartsWith("<")
                                ? DecodeHexToken(token.Groups[1].Value, cmap)
                                : DecodeLiteral(token.Groups[1].Value);
                            text = RepairShiftedText(CleanWhitespace(text));
                            if (text.Length > 0) pagePieces.Add(text);
                        }
                    }
                }

                content.PageTexts.Add(string.Join("\n", pagePieces));
            }

            content.PageCount = content.PageTexts.Count;
            content.PageTexts = RemoveRepeatedNoise(content.PageTexts);
            foreach (var page in content.PageTexts)
            {
                foreach (var rawLine in Regex.Split(page, @"\r?\n"))
                {
                    var line = CleanWhitespace(rawLine);
                    if (line.Length > 0)
                    {
                        content.CleanLines.Add(line);
                    }
                }
            }

            content.FullText = string.Join("\n", content.CleanLines);
            return content;
        }

        private static List<string> RemoveRepeatedNoise(List<string> pages)
        {
            if (pages == null || pages.Count <= 1)
            {
                return pages ?? new List<string>();
            }

            var lineHits = new Dictionary<string, int>();
            foreach (var page in pages)
            {
                var seen = new HashSet<string>();
                foreach (var rawLine in Regex.Split(page ?? string.Empty, @"\r?\n"))
                {
                    var line = CleanWhitespace(rawLine);
                    var key = Normalize(line);
                    if (line.Length == 0 || key.Length < 2 || key.Length > 120)
                    {
                        continue;
                    }
                    if (Regex.IsMatch(key, @"^(page\s*)?\d+(\s*/\s*\d+)?$"))
                    {
                        continue;
                    }
                    if (seen.Add(key))
                    {
                        lineHits[key] = lineHits.ContainsKey(key) ? lineHits[key] + 1 : 1;
                    }
                }
            }

            var threshold = Math.Max(2, (int)Math.Ceiling(pages.Count * 0.5));
            var repeated = new HashSet<string>(lineHits.Where(x => x.Value >= threshold).Select(x => x.Key));
            var cleaned = new List<string>();

            foreach (var page in pages)
            {
                var kept = new List<string>();
                foreach (var rawLine in Regex.Split(page ?? string.Empty, @"\r?\n"))
                {
                    var line = CleanWhitespace(rawLine);
                    var key = Normalize(line);
                    if (line.Length == 0) continue;
                    if (repeated.Contains(key)) continue;
                    if (Regex.IsMatch(key, @"^(page\s*)?\d+(\s*/\s*\d+)?$")) continue;
                    kept.Add(line);
                }
                cleaned.Add(string.Join("\n", kept));
            }

            return cleaned;
        }

        private static ExtractedContent ReadTextLikeFile(string path)
        {
            var content = CleanWhitespace(File.ReadAllText(path));
            var lines = Regex.Split(content, @"\r?\n")
                .Select(CleanWhitespace)
                .Where(x => x.Length > 0)
                .ToList();

            return new ExtractedContent
            {
                PageCount = 1,
                PageTexts = new List<string> { content },
                CleanLines = lines,
                FullText = string.Join("\n", lines)
            };
        }

        private static string[] GuessDocumentType(string fileName, string previewText)
        {
            var signal = Normalize(fileName + "\n" + previewText);
            var scores = new Dictionary<string, int>
            {
                { "rc", 0 },
                { "descriptif", 0 },
                { "cctp", 0 },
                { "dce", 0 },
                { "devis_descriptif", 0 },
                { "piece_ecrite_lot", 0 },
                { "autre", 1 }
            };

            if (Regex.IsMatch(signal, @"(^|[^a-z])rc([^a-z]|$)|reglement de consultation")) scores["rc"] += 8;
            if (Regex.IsMatch(signal, @"\brc\b|reglement de consultation|consultation restreinte|consultation")) scores["rc"] += 5;
            if (Regex.IsMatch(signal, @"cahier des prescriptions techniques|pieces ecrites|piece ecrite")) { scores["cctp"] += 6; scores["descriptif"] += 4; }
            if (Regex.IsMatch(signal, @"descriptif|pieces ecrites|piece ecrite|lot fluides|lot plomberie|lot cvc")) { scores["descriptif"] += 4; scores["piece_ecrite_lot"] += 2; }
            if (Regex.IsMatch(signal, @"\bcctp\b")) scores["cctp"] += 5;
            if (Regex.IsMatch(signal, @"\bdce\b|dossier de consultation")) scores["dce"] += 4;
            if (Regex.IsMatch(signal, @"devis descriptif")) scores["devis_descriptif"] += 5;
            if (Regex.IsMatch(signal, @"bordereau|prix|boq|dpgf|bpu")) scores["autre"] += 2;

            var ordered = scores.OrderByDescending(x => x.Value).ToList();
            var confidence = "faible";
            if (ordered[0].Value >= 5 && ordered[0].Value - ordered[1].Value >= 2) confidence = "elevee";
            else if (ordered[0].Value >= 3) confidence = "moyenne";

            return new[] { ordered[0].Key, confidence };
        }

        private static DocumentRecord ReadDocument(string path)
        {
            var ext = Path.GetExtension(path).ToLowerInvariant();
            ExtractedContent content;
            if (ext == ".pdf")
            {
                content = ReadPdfText(path);
            }
            else if (ext == ".csv" || ext == ".txt")
            {
                content = ReadTextLikeFile(path);
            }
            else
            {
                content = new ExtractedContent();
            }

            var preview = string.Join("\n", content.CleanLines.Take(60));
            var typeGuess = GuessDocumentType(Path.GetFileName(path), preview);

            return new DocumentRecord
            {
                name = Path.GetFileName(path),
                path = path,
                extension = ext,
                type_document = typeGuess[0],
                confiance_type = typeGuess[1],
                page_count = content.PageCount,
                preview = preview,
                full_text = content.FullText,
                clean_lines = content.CleanLines
            };
        }

        private static List<DocumentRecord> ReadDocuments(string folder)
        {
            return Directory.GetFiles(folder)
                .OrderBy(Path.GetFileName)
                .Where(path =>
                {
                    var ext = (Path.GetExtension(path) ?? string.Empty).ToLowerInvariant();
                    return ext == ".pdf" || ext == ".csv" || ext == ".txt";
                })
                .Select(ReadDocument)
                .ToList();
        }

        private static bool LooksLikeHeading(string line)
        {
            if (string.IsNullOrWhiteSpace(line)) return false;
            var trimmed = line.Trim();
            var normalized = Normalize(trimmed);
            if (trimmed.Length <= 120 && Regex.IsMatch(trimmed, @"^[0-9IVX\.\-\sA-Z\(\)/]{4,}$")) return true;
            if (Regex.IsMatch(normalized, @"^\d+(\.\d+)*\s+[a-z]")) return true;
            return false;
        }

        private static FieldValue EmptyField()
        {
            return new FieldValue { confidence = "non_trouve" };
        }

        private static bool ContainsLevelMarker(string value)
        {
            var normalized = Normalize(value);
            return normalized.Contains("sous-sol")
                || normalized.Contains("sous sol")
                || normalized.Contains("rdj")
                || normalized.Contains("rez de jardin")
                || normalized.Contains("rdc")
                || normalized.Contains("rez de chaussee")
                || Regex.IsMatch(normalized, @"\br\+\d+");
        }

        private static string NormalizeProjectCore(string value)
        {
            var normalized = CanonicalFieldKey(value);
            normalized = Regex.Replace(normalized, @"\b(projet|consultation|restreinte|lot|fluide|fluides|descriptif|dce|rc|objet|de|du|des|la|le|les|devis|bordereau|prix|construction|piece|pieces|ecrite|ecrites|version|ind|cctp|pour|sur|present|presente)\b", " ");
            return Regex.Replace(normalized, @"\s+", " ").Trim();
        }

        private static bool LooksLikeGenericProjectName(string value)
        {
            var normalized = CanonicalFieldKey(value);
            if (string.IsNullOrWhiteSpace(normalized) || normalized.Length < 2)
            {
                return true;
            }

            if (normalized == "d" || normalized == "nd" || normalized == "c")
            {
                return true;
            }

            var genericOnly = new[]
            {
                "projet",
                "projet de construction",
                "de construction",
                "description des ouvrages",
                "consultation restreinte",
                "objet de la consultation",
                "enjeu principal",
                "descriptif",
                "dce",
                "input",
                "output",
                "dossier",
                "documents",
                "document",
                "test"
            };

            if (genericOnly.Any(x => normalized == x))
            {
                return true;
            }

            return NormalizeProjectCore(value).Length < 3;
        }

        private static string CleanProjectNameValue(string value)
        {
            var cleaned = CleanWhitespace(value)
                .Trim(' ', ':', '-', ';', ',', '.', '/', '\\')
                .Replace("_", " ");
            cleaned = Regex.Replace(cleaned, @"\s+", " ").Trim();

            if (LooksLikeGenericProjectName(cleaned))
            {
                return string.Empty;
            }

            return cleaned;
        }

        private static bool LooksLikeProjectTitleNoise(string value)
        {
            var normalized = Normalize(value);
            if (string.IsNullOrWhiteSpace(normalized))
            {
                return true;
            }

            return normalized.Contains("consultation")
                || normalized.Contains("appel d'offre")
                || normalized.Contains("appel d offres")
                || normalized.Contains("descriptif")
                || normalized.Contains("cctp")
                || normalized.Contains("bordereau")
                || normalized.Contains("devis")
                || normalized.Contains("lot fluide")
                || normalized.Contains("lot fluides")
                || normalized.Contains("lot cvc")
                || normalized.Contains("plomberie")
                || normalized.Contains("climatisation")
                || normalized.Contains("chauffage")
                || normalized.Contains("ventilation")
                || normalized.Contains("construction d'un")
                || normalized.Contains("construction d un")
                || normalized.Contains("shob")
                || normalized.Contains("shon")
                || ContainsLevelMarker(value);
        }

        private static string CleanProjectTitleCandidate(string value)
        {
            var cleaned = CleanWhitespace(value)
                .Trim(' ', ':', '-', ';', ',', '.', '/', '\\');
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return string.Empty;
            }

            cleaned = Regex.Replace(cleaned,
                @"(?i)\s*[-,:;/]\s*(?:consultation restreinte|appel d['â€™]offres?|descriptif(?:\s+technique)?|cctp|bordereau(?:\s+des\s+prix)?|devis(?:\s+descriptif)?|lot\s+[a-z0-9\-\+\s]+|fluides?|plomberie|chauffage|climatisation|ventilation).*$",
                string.Empty).Trim();

            if (LooksLikeProjectTitleNoise(cleaned))
            {
                return string.Empty;
            }

            return CleanProjectNameValue(cleaned);
        }

        private static FieldValue FindExplicitProjectNameField(string folderName, IEnumerable<DocumentRecord> docs)
        {
            var inferred = InferProjectNameFromContext(folderName, docs);
            var inferredCore = NormalizeProjectCore(inferred);
            var candidates = new List<FieldValue>();

            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                var lines = (doc.clean_lines ?? new List<string>())
                    .Take(Math.Min((doc.clean_lines ?? new List<string>()).Count, 80))
                    .ToList();

                foreach (var line in lines)
                {
                    var cleanedLine = CleanWhitespace(line);
                    if (string.IsNullOrWhiteSpace(cleanedLine) || cleanedLine.Length > 120)
                    {
                        continue;
                    }

                    foreach (Match match in Regex.Matches(cleanedLine,
                        @"(?i)(?<value>(?:projet|operation)\s+[A-Z0-9][A-Za-z0-9&' \-]{1,60}|(?:siege social|residence|villa|tour|immeuble|complexe|centre|hotel)\s+[A-Z0-9][A-Za-z0-9&' \-]{1,60})"))
                    {
                        var candidateValue = CleanProjectTitleCandidate(match.Groups["value"].Value);
                        var candidateCore = NormalizeProjectCore(candidateValue);
                        if (string.IsNullOrWhiteSpace(candidateValue))
                        {
                            continue;
                        }
                        if (!string.IsNullOrWhiteSpace(inferredCore)
                            && (string.IsNullOrWhiteSpace(candidateCore)
                                || (!candidateCore.Contains(inferredCore) && !inferredCore.Contains(candidateCore))))
                        {
                            continue;
                        }

                        candidates.Add(new FieldValue
                        {
                            value = candidateValue,
                            source = doc.name,
                            evidence = cleanedLine,
                            confidence = "moyenne"
                        });
                    }

                    var labeled = Regex.Match(cleanedLine, @"(?i)^(?:titre|projet|operation)\s*[:\-]\s*(?<value>[^\r\n]{2,90})$");
                    if (labeled.Success)
                    {
                        var candidateValue = CleanProjectTitleCandidate(labeled.Groups["value"].Value);
                        var candidateCore = NormalizeProjectCore(candidateValue);
                        if (!string.IsNullOrWhiteSpace(candidateValue))
                        {
                            if (!string.IsNullOrWhiteSpace(inferredCore)
                                && (string.IsNullOrWhiteSpace(candidateCore)
                                    || (!candidateCore.Contains(inferredCore) && !inferredCore.Contains(candidateCore))))
                            {
                                continue;
                            }

                            candidates.Add(new FieldValue
                            {
                                value = candidateValue,
                                source = doc.name,
                                evidence = cleanedLine,
                                confidence = "elevee"
                            });
                        }
                    }
                }
            }

            var best = candidates
                .Where(x => !string.IsNullOrWhiteSpace(x.value))
                .OrderByDescending(x =>
                {
                    var score = 0;
                    var normalized = Normalize(x.value);
                    var core = NormalizeProjectCore(x.value);
                    if (!string.IsNullOrWhiteSpace(inferredCore) && (core.Contains(inferredCore) || inferredCore.Contains(core))) score += 8;
                    if (normalized.Contains("siege social") || normalized.Contains("residence") || normalized.Contains("tour") || normalized.Contains("villa")) score += 3;
                    if (string.Equals(DetectTypeFromSource(x.source), "descriptif", StringComparison.OrdinalIgnoreCase)
                        || string.Equals(DetectTypeFromSource(x.source), "rc", StringComparison.OrdinalIgnoreCase)) score += 2;
                    score += Math.Min(x.value.Length, 40) / 8;
                    return score;
                })
                .ThenByDescending(x => x.value.Length)
                .FirstOrDefault();

            return best ?? EmptyField();
        }

        private static string InferProjectNameFromContext(string folderName, IEnumerable<DocumentRecord> docs)
        {
            var folderCandidate = CleanProjectNameValue(Path.GetFileName(folderName ?? string.Empty));
            if (!string.IsNullOrWhiteSpace(folderCandidate))
            {
                return folderCandidate;
            }

            var stopwords = new HashSet<string>(new[]
            {
                "projet", "consultation", "restreinte", "lot", "fluide", "fluides", "descriptif", "dce",
                "rc", "bordereau", "prix", "ind", "version", "piece", "pieces", "ecrite", "ecrites",
                "cctp", "boq", "devis", "pdf", "xls", "xlsx", "doc", "docs", "c", "d"
            }, StringComparer.OrdinalIgnoreCase);

            var scores = new Dictionary<string, Tuple<string, int>>(StringComparer.OrdinalIgnoreCase);
            foreach (var name in (docs ?? Enumerable.Empty<DocumentRecord>())
                .Select(x => Path.GetFileNameWithoutExtension(x.name ?? string.Empty)))
            {
                foreach (Match match in Regex.Matches(name ?? string.Empty, @"[A-Za-z][A-Za-z0-9&']{2,}"))
                {
                    var token = CleanProjectNameValue(match.Value);
                    var key = CanonicalFieldKey(token);
                    if (string.IsNullOrWhiteSpace(token) || stopwords.Contains(key))
                    {
                        continue;
                    }

                    Tuple<string, int> current;
                    if (!scores.TryGetValue(key, out current))
                    {
                        scores[key] = Tuple.Create(token, 1);
                    }
                    else
                    {
                        scores[key] = Tuple.Create(current.Item1.Length >= token.Length ? current.Item1 : token, current.Item2 + 1);
                    }
                }
            }

            var best = scores.Values
                .OrderByDescending(x => x.Item2)
                .ThenByDescending(x => x.Item1.Length)
                .FirstOrDefault();

            return best != null ? best.Item1 : string.Empty;
        }

        private static FieldValue FindProjectNameField(string folderName, IEnumerable<DocumentRecord> docs)
        {
            var explicitCandidate = FindExplicitProjectNameField(folderName, docs);
            if (explicitCandidate != null && !string.IsNullOrWhiteSpace(explicitCandidate.value))
            {
                return explicitCandidate;
            }

            var inferred = InferProjectNameFromContext(folderName, docs);
            if (string.IsNullOrWhiteSpace(inferred))
            {
                return EmptyField();
            }

            return new FieldValue
            {
                value = inferred,
                source = "nom du dossier / noms de fichiers",
                evidence = inferred,
                confidence = "faible"
            };
        }

        private static string NormalizeAreaText(string value)
        {
            return CleanWhitespace(value)
                .Replace("Mñ", "m²")
                .Replace("mñ", "m²")
                .Replace("Pñ", "m²")
                .Replace("pñ", "m²");
        }

        private static bool LooksLikeInvalidObjectValue(string value)
        {
            var normalized = CanonicalFieldKey(value);
            if (string.IsNullOrWhiteSpace(normalized) || normalized.Length < 8)
            {
                return true;
            }

            if (normalized == "d" || normalized == "objet")
            {
                return true;
            }

            if (normalized.Contains("acte d engagement") || normalized.Contains("objet du present acte"))
            {
                return true;
            }

            if (normalized.Contains("apres avoir")
                || normalized.Contains("pris connaissance")
                || normalized.Contains("dossier de consultation")
                || normalized.Contains("present acte"))
            {
                return true;
            }

            return !ContainsAnyNormalized(value, "consultation", "marche", "travaux", "construction", "prestations", "lot");
        }

        private static string CleanObjectValue(string value)
        {
            var cleaned = CleanWhitespace(value).Trim(' ', ':', '-', ';', '.');
            return LooksLikeInvalidObjectValue(cleaned) ? string.Empty : cleaned;
        }

        private static string CleanAreaValue(string key, string value)
        {
            var cleaned = NormalizeAreaText(value).Trim(' ', ':', '-', ';', '.');
            var normalized = Normalize(cleaned);
            if (!Regex.IsMatch(cleaned, @"\d"))
            {
                return string.Empty;
            }

            if (CanonicalFieldKey(key) == "surface terrain" && (normalized.Contains("shob") || normalized.Contains("shon")))
            {
                return string.Empty;
            }

            if (CanonicalFieldKey(key) == "superficies globales shob" && normalized.Contains("terrain"))
            {
                return string.Empty;
            }

            return cleaned;
        }

        private static bool LooksLikeAddressSegment(string value)
        {
            var cleaned = CleanWhitespace(value);
            var normalized = Normalize(cleaned);
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return true;
            }

            return Regex.IsMatch(cleaned, @"^\d")
                || normalized.Contains("rue")
                || normalized.Contains("avenue")
                || normalized.Contains("av ")
                || normalized.Contains("boulevard")
                || normalized.Contains("bd ")
                || normalized.Contains("route")
                || normalized.Contains("appt")
                || normalized.Contains("etage")
                || normalized.Contains("casablanca")
                || normalized.Contains("rabat")
                || normalized.Contains("maroc")
                || normalized.Contains("tel")
                || normalized.Contains("mob")
                || normalized.Contains("bp ")
                || normalized.Contains("quartier");
        }

        private static bool LooksLikeEntityNameSegment(string value)
        {
            var cleaned = CleanWhitespace(value);
            var normalized = CanonicalFieldKey(cleaned);
            if (string.IsNullOrWhiteSpace(cleaned) || cleaned.Length < 3 || cleaned.Length > 90)
            {
                return false;
            }

            if (LooksLikeAddressSegment(cleaned) || LooksLikeRoleOnlyArtifact(cleaned))
            {
                return false;
            }

            if (normalized == "structure"
                || normalized == "technique"
                || normalized == "fluides"
                || normalized == "fluide"
                || normalized == "securite"
                || normalized == "securite incendie"
                || normalized == "controle")
            {
                return false;
            }

            return Regex.IsMatch(cleaned, @"\p{L}");
        }

        private static string TrimIntervenantAddressSuffix(string value)
        {
            var cleaned = CleanWhitespace(value).Replace("\n", " ");
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return string.Empty;
            }

            var parts = Regex.Split(cleaned, @"\s+-\s+|,\s*")
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .ToList();

            if (!parts.Any())
            {
                return cleaned;
            }

            if (LooksLikeEntityNameSegment(parts[0]) && parts.Skip(1).Any(LooksLikeAddressSegment))
            {
                return parts[0];
            }

            return cleaned;
        }

        private static string TrimDanglingIntervenantTail(string value)
        {
            var cleaned = CleanWhitespace(value).Trim();
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return string.Empty;
            }

            cleaned = Regex.Replace(cleaned, @"[\|\-/:;,]+$", string.Empty).Trim();
            cleaned = Regex.Replace(cleaned, @"\b(et|and)\s*$", string.Empty, RegexOptions.IgnoreCase).Trim();
            return cleaned;
        }

        private static FieldValue FindField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback, string[] labels, string[] patterns)
        {
            var candidate = FindFieldInDocs(preferred, labels, patterns);
            if (candidate != null) return candidate;
            return FindFieldInDocs(fallback, labels, patterns) ?? EmptyField();
        }

        private static FieldValue FindIntervenantField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback, params string[] concepts)
        {
            var candidate = FindIntervenantFieldInDocs(preferred, concepts);
            if (candidate != null) return candidate;
            return FindIntervenantFieldInDocs(fallback, concepts) ?? EmptyField();
        }

        private static FieldValue FindFieldInDocs(IEnumerable<DocumentRecord> docs, string[] labels, string[] patterns)
        {
            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                if (labels != null)
                {
                    for (var i = 0; i < doc.clean_lines.Count; i++)
                    {
                        var line = doc.clean_lines[i];
                        var normalized = Normalize(line);
                        foreach (var label in labels)
                        {
                            var labelNorm = Normalize(label);
                            if (!normalized.Contains(labelNorm)) continue;
                            var value = line;
                            var parts = line.Split(new[] { ':', ';', '-' }, 2);
                            if (parts.Length > 1 && Normalize(parts[0]).Contains(labelNorm))
                            {
                                value = CleanWhitespace(parts[1]);
                            }
                            else
                            {
                                value = CleanWhitespace(Regex.Replace(line, Regex.Escape(label), string.Empty, RegexOptions.IgnoreCase).Trim(' ', ':', '-'));
                            }

                            if (value.Length == 0 || Normalize(value) == labelNorm)
                            {
                                var window = new List<string>();
                                for (var j = i + 1; j < Math.Min(i + 4, doc.clean_lines.Count); j++)
                                {
                                    if (LooksLikeHeading(doc.clean_lines[j])) break;
                                    window.Add(doc.clean_lines[j]);
                                }
                                value = CleanWhitespace(string.Join(" ", window));
                            }

                            if (value.Length > 0)
                            {
                                return new FieldValue { value = value, source = doc.name, evidence = line, confidence = "elevee" };
                            }
                        }
                    }
                }

                if (patterns != null)
                {
                    foreach (var pattern in patterns)
                    {
                        var match = Regex.Match(doc.full_text ?? string.Empty, pattern, RegexOptions.IgnoreCase | RegexOptions.Multiline);
                        if (match.Success)
                        {
                            var value = CleanWhitespace(match.Groups["value"].Value);
                            if (value.Length > 0)
                            {
                                return new FieldValue { value = value, source = doc.name, evidence = CleanWhitespace(match.Value), confidence = "moyenne" };
                            }
                        }
                    }
                }
            }

            return null;
        }

        private static FieldValue FindIntervenantFieldInDocs(IEnumerable<DocumentRecord> docs, params string[] concepts)
        {
            var normalizedConcepts = concepts
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .Select(Normalize)
                .ToList();

            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                var lines = doc.clean_lines.Take(Math.Min(doc.clean_lines.Count, 90)).ToList();
                for (var i = 0; i < lines.Count; i++)
                {
                    var spans = new[]
                    {
                        new { Count = 1, Text = Normalize(lines[i]) },
                        new { Count = 2, Text = Normalize(lines[i] + " " + SafeLine(lines, i + 1)) },
                        new { Count = 3, Text = Normalize(lines[i] + " " + SafeLine(lines, i + 1) + " " + SafeLine(lines, i + 2)) }
                    };

                    string matchedConcept = null;
                    var matchedSpan = 0;
                    foreach (var span in spans)
                    {
                        matchedConcept = normalizedConcepts.FirstOrDefault(spanConcept => span.Text.Contains(spanConcept));
                        if (!string.IsNullOrWhiteSpace(matchedConcept))
                        {
                            matchedSpan = span.Count;
                            break;
                        }
                    }

                    if (string.IsNullOrWhiteSpace(matchedConcept))
                    {
                        continue;
                    }

                    var inlineValue = ExtractInlineValue(lines[i], matchedConcept);
                    if (!string.IsNullOrWhiteSpace(inlineValue)
                        && !IsIntervenantBoundaryLine(inlineValue)
                        && !LooksLikeIntervenantNoise(inlineValue)
                        && !ConflictsWithIntervenantConcept(inlineValue, matchedConcept))
                    {
                        return new FieldValue { value = inlineValue, source = doc.name, evidence = lines[i], confidence = "elevee" };
                    }

                    var collected = new List<string>();
                    for (var j = i + matchedSpan; j < Math.Min(i + matchedSpan + 4, lines.Count); j++)
                    {
                        var candidate = CleanWhitespace(lines[j]);
                        if (candidate.Length == 0)
                        {
                            continue;
                        }
                        if (IsIntervenantBoundaryLine(candidate))
                        {
                            break;
                        }
                        collected.Add(candidate);
                    }

                    var value = CleanWhitespace(string.Join(" ", collected));
                    if (!string.IsNullOrWhiteSpace(value)
                        && !LooksLikeIntervenantNoise(value)
                        && !ConflictsWithIntervenantConcept(value, matchedConcept))
                    {
                        var evidenceParts = new List<string>();
                        for (var k = i; k < Math.Min(i + matchedSpan, lines.Count); k++)
                        {
                            evidenceParts.Add(lines[k]);
                        }
                        return new FieldValue
                        {
                            value = value,
                            source = doc.name,
                            evidence = CleanWhitespace(string.Join(" ", evidenceParts)),
                            confidence = "elevee"
                        };
                    }
                }
            }

            return null;
        }

        private static string SafeLine(List<string> lines, int index)
        {
            return index >= 0 && index < lines.Count ? lines[index] : string.Empty;
        }

        private static string ExtractInlineValue(string line, string normalizedConcept)
        {
            if (string.IsNullOrWhiteSpace(line) || string.IsNullOrWhiteSpace(normalizedConcept))
            {
                return string.Empty;
            }

            var normalizedLine = Normalize(line);
            var conceptIndex = normalizedLine.IndexOf(normalizedConcept, StringComparison.Ordinal);
            if (conceptIndex < 0)
            {
                return string.Empty;
            }

            var separators = new[] { ':', '-', ';' };
            var separatorIndex = line.IndexOfAny(separators);
            if (separatorIndex >= 0 && separatorIndex + 1 < line.Length)
            {
                return CleanWhitespace(line.Substring(separatorIndex + 1));
            }

            var raw = line;
            foreach (var token in normalizedConcept.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries))
            {
                raw = Regex.Replace(raw, @"\b" + Regex.Escape(token) + @"\b", string.Empty, RegexOptions.IgnoreCase);
            }

            return CleanWhitespace(raw.Trim(' ', ':', '-', ';', '/'));
        }

        private static bool IsIntervenantBoundaryLine(string line)
        {
            if (string.IsNullOrWhiteSpace(line))
            {
                return true;
            }

            var normalized = Normalize(line);
            var boundarySignals = new[]
            {
                "maitre d'ouvrage", "maitrise d'ouvrage", "moa", "client", "promoteur",
                "maitre d'oeuvre", "maitrise d'oeuvre", "moe", "architecte", "architectes",
                "bet", "bureau d'etudes", "bureau d'etude", "fluides", "structure", "securite incendie", "ssi",
                "bureau de controle", "controle technique", "opc", "economiste", "lot", "version", "date"
            };

            if (boundarySignals.Any(signal => normalized.Contains(Normalize(signal))))
            {
                return true;
            }

            var trimmed = line.Trim();
            if (trimmed.Length <= 32 && Regex.IsMatch(trimmed, @"^[A-Z0-9 /&\-\(\)]+$"))
            {
                return true;
            }

            return false;
        }

        private static bool ConflictsWithIntervenantConcept(string value, string normalizedConcept)
        {
            if (string.IsNullOrWhiteSpace(value) || string.IsNullOrWhiteSpace(normalizedConcept))
            {
                return false;
            }

            var normalizedValue = Normalize(value);
            var concept = Normalize(normalizedConcept);

            if ((concept.Contains("maitre d'ouvrage") || concept.Contains("maitrise d'ouvrage") || concept.Contains("client") || concept.Contains("promoteur"))
                && (LooksLikeAdministrativeRegion(value)
                    || normalizedValue.Contains("royaume du maroc")
                    || normalizedValue.Contains("arrondissement")))
            {
                return true;
            }

            var isBetConcept = concept.Contains("bet") || concept.Contains("bureau d'etudes") || concept.Contains("bureau d'etude");
            if (isBetConcept && (
                    normalizedValue.Contains("opc")
                    || normalizedValue.Contains("ordonnancement")
                    || normalizedValue.Contains("pilotage")
                    || normalizedValue.Contains("coordination")
                    || normalizedValue.Contains("directeur de projets")
                    || normalizedValue.Contains("directeur de projet")
                    || normalizedValue.Contains("amo")
                    || normalizedValue.Contains("amo hqe")
                    || normalizedValue.Contains("maitrise d'ouvrage")
                    || normalizedValue.Contains("maitre d'ouvrage")
                    || normalizedValue.Contains("bureau de controle")
                    || normalizedValue.Contains("controle technique")))
            {
                return true;
            }

            return false;
        }

        private static bool ContainsDurationUnit(string value)
        {
            return Regex.IsMatch(Normalize(value), @"\b(\d+([,\.]\d+)?)\s*(jour|jours|semaine|semaines|mois|an|ans|annee|annees)\b");
        }

        private static bool LooksLikeDateOnly(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return false;
            }

            var normalized = Normalize(value);
            if (Regex.IsMatch(normalized, @"^\s*\d{1,2}[\/\-.]\d{1,2}[\/\-.]\d{2,4}\s*$"))
            {
                return true;
            }

            if (Regex.IsMatch(normalized, @"^\s*\d{4}[\/\-.]\d{1,2}[\/\-.]\d{1,2}\s*$"))
            {
                return true;
            }

            return Regex.IsMatch(normalized, @"\b\d{1,2}\s+(janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre)\s+\d{4}\b");
        }

        private static bool LooksLikeOfferDeadline(string value)
        {
            var normalized = Normalize(value);
            if (string.IsNullOrWhiteSpace(normalized))
            {
                return false;
            }

            if (LooksLikeDateOnly(value))
            {
                return true;
            }

            return normalized.Contains("date limite")
                || normalized.Contains("remise des offres")
                || normalized.Contains("remise des plis")
                || normalized.Contains("ouverture des plis")
                || normalized.Contains("seance d ouverture")
                || normalized.Contains("depot des offres");
        }

        private static bool ContainsAnyNormalized(string value, params string[] markers)
        {
            var normalized = Normalize(value);
            return markers.Any(marker => normalized.Contains(Normalize(marker)));
        }

        private static bool LooksLikeLocationNoise(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return true;
            }

            var normalized = Normalize(value);
            return normalized.Contains("fabricant")
                || normalized.Contains("representant")
                || normalized.Contains("notices d'emploi")
                || normalized.Contains("notice d'entretien")
                || normalized.Contains("certificats de garantie")
                || normalized.Contains("catalogue")
                || normalized.Contains("documentation technique")
                || normalized.Contains("modalites de paiement")
                || normalized.Contains("facture")
                || normalized.Contains("decompte")
                || normalized.Contains("offres")
                || normalized.Contains("terrasses")
                || normalized.Contains("balcons")
                || normalized.Contains("sanitaires")
                || normalized.Contains("appareils");
        }

        private static bool LooksLikeLocationValue(string value)
        {
            var cleaned = CleanWhitespace(value);
            if (string.IsNullOrWhiteSpace(cleaned) || cleaned.Length > 140 || LooksLikeLocationNoise(cleaned))
            {
                return false;
            }

            var tokenCount = Normalize(cleaned).Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries).Length;
            if (tokenCount > 18)
            {
                return false;
            }

            if (ContainsAnyNormalized(cleaned, "boulevard", "bd", "avenue", "av", "rue", "route", "lotissement", "domaine", "domaines", "quartier", "zone", "ilot", "lot", "arrondissement", "commune", "ville", "casablanca", "rabat", "marrakech", "tanger", "agadir", "fes", "kenitra", "settat", "ain"))
            {
                return true;
            }

            return Regex.IsMatch(cleaned, @"^[A-Z][\p{L}'\-]+(?:\s+[A-Z][\p{L}'\-]+){0,2}$")
                || Regex.IsMatch(cleaned, @"^[A-Z][\p{L}'\-\s]{2,}(?:\s*[-,]\s*[A-Z][\p{L}'\-\s]{2,}){1,2}$");
        }

        private static bool LooksLikeSitePreciseLocation(string value)
        {
            var normalized = Normalize(value);
            return normalized.Contains("domaines d'anfa")
                || normalized.Contains("domaine")
                || normalized.Contains("domaines")
                || normalized.Contains("lotissement")
                || normalized.Contains("quartier")
                || normalized.Contains("ilot")
                || normalized.Contains("site")
                || normalized.Contains("rond point")
                || normalized.Contains("boulevard")
                || normalized.Contains("avenue")
                || normalized.Contains("corniche")
                || normalized.Contains("ain diab");
        }

        private static bool LooksLikeOfficeAddressLocation(string value)
        {
            var normalized = Normalize(value);
            return normalized.Contains("office")
                || normalized.Contains("business")
                || normalized.Contains("tower")
                || normalized.Contains("towers")
                || normalized.Contains("main street")
                || normalized.Contains("etage")
                || normalized.Contains("appt")
                || normalized.Contains("appartement")
                || normalized.Contains("bureau");
        }

        private static bool LooksLikeRoleOnlyArtifact(string value)
        {
            var normalized = Normalize(value);
            if (string.IsNullOrWhiteSpace(normalized))
            {
                return true;
            }

            var roleOnly = new[]
            {
                "maitre d'ouvrage",
                "maitrise d'ouvrage",
                "maitre d'oeuvre",
                "maitrise d'oeuvre",
                "architecte",
                "architectes",
                "bureau d'etudes",
                "bureau d'etudes techniques",
                "bet",
                "bet technique",
                "bet fluides",
                "bet structure",
                "bet securite incendie",
                "bet securite",
                "bureau de controle",
                "controle technique",
                "opc",
                "amo hqe"
            };

            return roleOnly.Any(role => normalized == Normalize(role));
        }

        private static bool LooksLikeIntervenantNoise(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return true;
            }

            var cleaned = CleanWhitespace(value);
            var normalized = Normalize(cleaned);
            if (cleaned.Length > 180 || LooksLikeRoleOnlyArtifact(cleaned))
            {
                return true;
            }

            return normalized.Contains("proces verbal")
                || normalized.Contains("facture")
                || normalized.Contains("decompte")
                || normalized.Contains("garantie")
                || normalized.Contains("catalogue")
                || normalized.Contains("feront l'objet")
                || normalized.Contains("notices d'emploi")
                || normalized.Contains("certificats de garantie")
                || normalized.Contains("wilaya")
                || normalized.Contains("prefecture")
                || normalized.Contains("province")
                || normalized.Contains("region")
                || normalized.Contains("arrondissement")
                || normalized.Contains("opc")
                || normalized.Contains("ordonnancement")
                || normalized.Contains("pilotage")
                || normalized.Contains("coordination")
                || normalized.Contains("directeur de projets")
                || normalized.Contains("directeur de projet")
                || normalized.Contains("amo hqe");
        }

        private static string StripIntervenantRolePrefix(string value)
        {
            var cleaned = CleanWhitespace(value);
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return string.Empty;
            }

            var patterns = new[]
            {
                @"^(?:architecte(?:s)?|maitre\s*d['’]oeuvre|maitrise\s*d['’]oeuvre|moe)\s*[:\-]\s*",
                @"^(?:maitre\s*d['’]ouvrage|maitrise\s*d['’]ouvrage|moa|client|promoteur)\s*[:\-]\s*",
                @"^(?:bureau\s*d['’]etudes(?:\s+techniques|\s+fluides|\s+structure|\s+securite\s+incendie)?|bet(?:\s+technique|\s+fluides|\s+structure|\s+securite\s+incendie|\s+securite)?)\s*[:\-]\s*",
                @"^(?:bureau\s+de\s+controle|controle\s+technique)\s*[:\-]\s*",
                @"^(?:opc|ordonnancement(?:,\s*pilotage(?:\s*et)?\s*coordination)?|pilotage(?:\s*et)?\s*coordination)\s*[:\-]\s*",
                @"^(?:amo\s+hqe|assistance\s+a\s+maitrise\s+d['â€™]ouvrage\s+hqe)\s*[:\-]\s*"
            };

            foreach (var pattern in patterns)
            {
                cleaned = Regex.Replace(cleaned, pattern, string.Empty, RegexOptions.IgnoreCase).Trim();
            }

            return cleaned.Trim('\'', '"', ' ', '-', ':', ';');
        }

        private static bool LooksLikeInvalidIntervenantValue(string key, string value)
        {
            var cleaned = StripIntervenantRolePrefix(value);
            var normalized = Normalize(cleaned);
            var fieldKey = Normalize(key);

            if (string.IsNullOrWhiteSpace(normalized))
            {
                return true;
            }

            if (cleaned.Length < 3 || normalized == "s")
            {
                return true;
            }

            if (cleaned.IndexOf(" vs ", StringComparison.OrdinalIgnoreCase) >= 0
                || normalized.Contains("d'apres")
                || normalized.Contains("verification recommandee")
                || normalized.Contains("non specifie")
                || normalized.Contains("pas explicitement")
                || normalized.Contains("pas clairement")
                || normalized.Contains("contexte de")
                || normalized.Contains("a confirmer")
                || normalized.Contains("sous couvert")
                || normalized.Contains("prescrit par"))
            {
                return true;
            }

            if (LooksLikeRoleOnlyArtifact(cleaned))
            {
                return true;
            }

            if (LooksLikeAddressSegment(cleaned))
            {
                return true;
            }

            if (normalized == "structure"
                || normalized == "technique"
                || normalized == "fluides"
                || normalized == "fluide"
                || normalized == "securite"
                || normalized == "securite incendie"
                || normalized == "controle")
            {
                return true;
            }

            if ((fieldKey.Contains("maitrise_ouvrage") || fieldKey.Contains("maitrise ouvrage"))
                && (LooksLikeAdministrativeRegion(cleaned)
                    || normalized.Contains("arrondissement")
                    || normalized.Contains("royaume du maroc")))
            {
                return true;
            }

            if ((fieldKey.Contains("bet_technique_fluides") || fieldKey.Contains("bet technique fluides"))
                && (normalized.Contains("lot fluides")
                    || normalized.Contains("lot cvc")
                    || normalized.Contains("lot plomberie")
                    || normalized.Contains("amodev")
                    || normalized.Contains("opc")
                    || normalized.Contains("ordonnancement")
                    || normalized.Contains("pilotage")
                    || normalized.Contains("coordination")
                    || normalized.Contains("directeur de projet")
                    || normalized.Contains("directeur de projets")
                    || normalized.Contains("amo hqe")))
            {
                return true;
            }

            return false;
        }

        private static FieldValue NormalizeIntervenantFieldValue(string key, FieldValue field)
        {
            if (field == null || string.IsNullOrWhiteSpace(field.value))
            {
                return EmptyField();
            }

            var cleaned = TrimDanglingIntervenantTail(TrimIntervenantAddressSuffix(StripIntervenantRolePrefix(field.value)));
            if (LooksLikeInvalidIntervenantValue(key, cleaned) || LooksLikeIntervenantNoise(cleaned))
            {
                return EmptyField();
            }

            return new FieldValue
            {
                value = cleaned,
                source = field.source,
                evidence = field.evidence,
                confidence = string.IsNullOrWhiteSpace(field.confidence) ? "moyenne" : field.confidence
            };
        }

        private static bool LooksLikeAdministrativeRegion(string value)
        {
            var normalized = Normalize(value);
            return normalized.Contains("wilaya")
                || normalized.Contains("region")
                || normalized.Contains("prefecture")
                || normalized.Contains("province");
        }

        private static bool LooksLikeDetailedConsistance(string value)
        {
            var normalized = Normalize(value);
            var score = 0;
            if (Regex.IsMatch(normalized, @"\b\d+\s+(immeubles?|batiments?|villas?|tours?|blocs?)\b")) score += 3;
            if (Regex.IsMatch(normalized, @"\br\+\d+")) score += 2;
            if (normalized.Contains("sous-sol") || normalized.Contains("sous sol")) score += 2;
            if (normalized.Contains("rdj") || normalized.Contains("rez de jardin")) score += 1;
            if (normalized.Contains("rdc") || normalized.Contains("rez de chaussee")) score += 1;
            if (normalized.Contains("attique")) score += 1;
            return score >= 3;
        }

        private static bool LooksGenericConsistance(string value)
        {
            var normalized = Normalize(value);
            return !LooksLikeDetailedConsistance(value) &&
                (normalized.Contains("groupement d'habitations")
                || normalized.Contains("residence")
                || normalized.Contains("projet residentiel")
                || normalized.Contains("ensemble immobilier"));
        }

        private static bool LooksLikeConsistanceNoise(string value)
        {
            var normalized = Normalize(value);
            return normalized.Contains("tel")
                || normalized.Contains("mob")
                || normalized.Contains("fax")
                || normalized.Contains("bureau de controle")
                || normalized.Contains("bet securite incendie");
        }

        private static string CleanConsistanceValue(string value)
        {
            var cleaned = CleanWhitespace(value);
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return string.Empty;
            }

            var normalized = Normalize(cleaned);
            var anchors = new[] { "projet", "construction", "residence", "groupement", "siege", "batiment", "immeubles" };
            var startIndex = -1;
            foreach (var anchor in anchors)
            {
                var index = normalized.IndexOf(anchor, StringComparison.Ordinal);
                if (index >= 0 && (startIndex < 0 || index < startIndex))
                {
                    startIndex = index;
                }
            }

            if (startIndex > 0 && ContainsLevelMarker(cleaned.Substring(startIndex)))
            {
                cleaned = cleaned.Substring(startIndex);
            }

            cleaned = Regex.Replace(cleaned, @"(?i)(?:T[ée]l\.?|Tel\.?|Mob\.?|Fax\.?).*$", string.Empty).Trim(' ', '-', ';', ',', '.');
            return LooksLikeConsistanceNoise(cleaned) ? string.Empty : cleaned;
        }

        private static bool LooksLikePartialConsultationScope(string value)
        {
            var normalized = Normalize(value);
            return normalized.Contains("lot")
                || normalized.Contains("appel d'offre")
                || normalized.Contains("consultation")
                || normalized.Contains("tranche")
                || normalized.Contains("phase")
                || Regex.IsMatch(normalized, @"\bimmeubles?\s+[a-z](?:\s*&\s*[a-z])?\b");
        }

        private static FieldValue ChooseBetterLocation(FieldValue current, FieldValue candidate)
        {
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return current;
            }

            if (current == null || string.IsNullOrWhiteSpace(current.value))
            {
                return candidate;
            }

            var currentValid = LooksLikeLocationValue(current.value);
            var candidateValid = LooksLikeLocationValue(candidate.value);
            if (!currentValid && candidateValid)
            {
                return candidate;
            }

            if (currentValid && !candidateValid)
            {
                return current;
            }

            var currentAdmin = LooksLikeAdministrativeRegion(current.value);
            var candidateAdmin = LooksLikeAdministrativeRegion(candidate.value);
            if (currentAdmin && !candidateAdmin)
            {
                return candidate;
            }

            var currentPrecise = LooksLikeSitePreciseLocation(current.value);
            var candidatePrecise = LooksLikeSitePreciseLocation(candidate.value);
            if (!currentPrecise && candidatePrecise)
            {
                return candidate;
            }
            if (currentPrecise && !candidatePrecise)
            {
                return current;
            }

            var currentOffice = LooksLikeOfficeAddressLocation(current.value);
            var candidateOffice = LooksLikeOfficeAddressLocation(candidate.value);
            if (currentOffice && !candidateOffice)
            {
                return candidate;
            }
            if (!currentOffice && candidateOffice)
            {
                return current;
            }

            if (current.value.Length >= candidate.value.Length + 15 && current.value.Contains(","))
            {
                return current;
            }

            return candidate.value.Length > current.value.Length ? candidate : current;
        }

        private static FieldValue ChooseMoreDetailedConsistance(FieldValue current, FieldValue candidate)
        {
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return current;
            }

            if (current == null || string.IsNullOrWhiteSpace(current.value))
            {
                return candidate;
            }

            if (LooksGenericConsistance(current.value) && LooksLikeDetailedConsistance(candidate.value))
            {
                return candidate;
            }

            if (!LooksLikeDetailedConsistance(current.value) && LooksLikeDetailedConsistance(candidate.value))
            {
                return candidate;
            }

            var currentNorm = Normalize(current.value);
            var candidateNorm = Normalize(candidate.value);
            var currentScoped = currentNorm.Contains("composante")
                || currentNorm.Contains("townhaus")
                || Regex.IsMatch(currentNorm, @"\bimmeubles?\s+[a-z](?:\s*&\s*[a-z])?\b");
            var candidateScoped = candidateNorm.Contains("composante")
                || candidateNorm.Contains("townhaus")
                || Regex.IsMatch(candidateNorm, @"\bimmeubles?\s+[a-z](?:\s*&\s*[a-z])?\b");
            if (!currentScoped && candidateScoped)
            {
                return candidate;
            }

            return candidate.value.Length > current.value.Length ? candidate : current;
        }

        private static List<FieldValue> CollectIntervenantCandidates(IEnumerable<DocumentRecord> docs, params string[] concepts)
        {
            var results = new List<FieldValue>();
            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                var candidate = FindIntervenantFieldInDocs(new[] { doc }, concepts);
                if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
                {
                    continue;
                }

                if (!results.Any(x => CanonicalFieldKey(x.value) == CanonicalFieldKey(candidate.value)))
                {
                    results.Add(candidate);
                }
            }

            return results;
        }

        private static List<FieldValue> CollectFieldCandidates(IEnumerable<DocumentRecord> docs, string[] labels, string[] patterns)
        {
            var results = new List<FieldValue>();
            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                var candidate = FindFieldInDocs(new[] { doc }, labels, patterns);
                if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
                {
                    continue;
                }

                if (!results.Any(x => CanonicalFieldKey(x.value) == CanonicalFieldKey(candidate.value)))
                {
                    results.Add(candidate);
                }
            }

            return results;
        }

        private static bool AreFieldValuesCompatible(string left, string right)
        {
            var canonicalLeft = CanonicalFieldKey(left);
            var canonicalRight = CanonicalFieldKey(right);

            if (string.IsNullOrWhiteSpace(canonicalLeft) || string.IsNullOrWhiteSpace(canonicalRight))
            {
                return false;
            }

            if (canonicalLeft == canonicalRight)
            {
                return true;
            }

            if (canonicalLeft.Contains(canonicalRight) || canonicalRight.Contains(canonicalLeft))
            {
                return true;
            }

            var leftTokens = canonicalLeft.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries)
                .Where(x => x.Length > 2)
                .ToHashSet(StringComparer.Ordinal);
            var rightTokens = canonicalRight.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries)
                .Where(x => x.Length > 2)
                .ToHashSet(StringComparer.Ordinal);

            if (!leftTokens.Any() || !rightTokens.Any())
            {
                return false;
            }

            var overlap = leftTokens.Intersect(rightTokens, StringComparer.Ordinal).Count();
            var ratio = (double)overlap / Math.Min(leftTokens.Count, rightTokens.Count);
            return ratio >= 0.8;
        }

        private static List<FieldValue> CollapseCompatibleFieldValues(IEnumerable<FieldValue> candidates)
        {
            var ordered = (candidates ?? Enumerable.Empty<FieldValue>())
                .Where(x => x != null && !string.IsNullOrWhiteSpace(x.value))
                .GroupBy(x => CanonicalFieldKey(x.value))
                .Select(group => group
                    .OrderByDescending(item => CleanWhitespace(item.value).Length)
                    .ThenBy(item => item.source ?? string.Empty, StringComparer.OrdinalIgnoreCase)
                    .First())
                .OrderByDescending(x => CleanWhitespace(x.value).Length)
                .ToList();

            var collapsed = new List<FieldValue>();
            foreach (var candidate in ordered)
            {
                if (collapsed.Any(existing => AreFieldValuesCompatible(existing.value, candidate.value)))
                {
                    continue;
                }

                collapsed.Add(candidate);
            }

            return collapsed
                .OrderBy(x => x.source ?? string.Empty, StringComparer.OrdinalIgnoreCase)
                .ThenBy(x => x.value ?? string.Empty, StringComparer.OrdinalIgnoreCase)
                .ToList();
        }

        private static void AddAmbiguityIfNeeded(List<string> ambiguities, string label, IEnumerable<FieldValue> candidates)
        {
            var values = CollapseCompatibleFieldValues(candidates);

            if (values.Count <= 1)
            {
                return;
            }

            var summary = string.Join(" ; ", values.Select(x => x.value + " (d'apres " + DescribeDocumentTypeForDisplay(x.source) + ")"));
            var message = "Verification recommandee sur " + label + " : " + summary + ".";
            if (!ambiguities.Any(x => CanonicalFieldKey(x) == CanonicalFieldKey(message)))
            {
                ambiguities.Add(message);
            }
        }

        private static string BuildSourceAwareAmbiguityMessage(string key, FieldValue first, FieldValue second)
        {
            var values = CollapseCompatibleFieldValues(new[] { first, second });
            if (values.Count <= 1)
            {
                return string.Empty;
            }

            var label = FriendlyFieldLabel(key);
            var summary = string.Join(" ; ", values.Select(x => x.value + " (d'apres " + DescribeDocumentTypeForDisplay(x.source) + ")"));
            return "Verification recommandee sur " + label + " : " + summary + ".";
        }

        private static FieldValue FindStrictDurationField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:duree previsionnelle des travaux|duree des travaux|delai d['’]execution|delai contractuel)\s*[:\-]?\s*(?<value>[^\r\n]+)",
                @"(?im)(?:les travaux seront executes dans un delai de|delai global d['’]execution de)\s*(?<value>[^\r\n]+)"
            };

            var candidate = FindField(preferred, fallback, null, patterns);
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return EmptyField();
            }

            return ContainsDurationUnit(candidate.value) && !LooksLikeDateOnly(candidate.value) ? candidate : EmptyField();
        }

        private static FieldValue FindStrictOfferValidityField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:delai de validite des offres|validite des offres)\s*[:\-]?\s*(?<value>[^\r\n]+)",
                @"(?im)(?:les concurrents restent engages par leurs offres pendant|les offres demeurent valables pendant)\s*(?<value>[^\r\n]+)"
            };

            var candidate = FindField(preferred, fallback, null, patterns);
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return EmptyField();
            }

            if (LooksLikeOfferDeadline(candidate.value) || !ContainsDurationUnit(candidate.value))
            {
                return EmptyField();
            }

            return candidate;
        }

        private static FieldValue FindOfferDeadlineField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:date limite de remise des offres|date limite de remise|date de remise des offres|remise des offres)\s*[:\-]?\s*(?<value>[^\r\n]+)",
                @"(?im)(?:avant le|au plus tard le)\s*(?<value>\d{1,2}[\/\-.]\d{1,2}[\/\-.]\d{2,4})"
            };

            var candidate = FindField(preferred, fallback, null, patterns);
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return EmptyField();
            }

            if (!LooksLikeOfferDeadline(candidate.value))
            {
                return EmptyField();
            }

            return candidate;
        }

        private static FieldValue FindAssuranceTrcField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:assurance\s+trc|tous\s+risques\s+chantier)\s*[:\-]?\s*(?<value>[^\r\n]+)",
                @"(?im)(?<value>[^.\r\n]*\b0[,.]08\s*%[^.\r\n]*\b(?:trc|tous risques chantier)[^.\r\n]*)",
                @"(?im)(?<value>[^.\r\n]*\b(?:trc|tous risques chantier)[^.\r\n]*\b0[,.]08\s*%[^.\r\n]*)"
            };

            return FindField(preferred, fallback, null, patterns) ?? EmptyField();
        }

        private static FieldValue FindScopedConsistanceField(IEnumerable<DocumentRecord> docs)
        {
            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                for (var i = 0; i < doc.clean_lines.Count; i++)
                {
                    var window = CleanWhitespace(string.Join(" ", doc.clean_lines.Skip(i).Take(4)));
                    var normalized = Normalize(window);
                    var looksScoped = normalized.Contains("composante")
                        || normalized.Contains("townhaus")
                        || normalized.Contains("villas")
                        || Regex.IsMatch(normalized, @"\bimmeubles?\s+[a-z](?:\s*&\s*[a-z])?\b")
                        || normalized.Contains("objet du present appel d'offre")
                        || normalized.Contains("emergences r+7")
                        || normalized.Contains("sous-sol en commun")
                        || normalized.Contains("sous sol en commun");

                    if (looksScoped && LooksLikeDetailedConsistance(window))
                    {
                        return new FieldValue
                        {
                            value = window,
                            source = doc.name,
                            evidence = window,
                            confidence = "moyenne"
                        };
                    }
                }
            }

            return EmptyField();
        }

        private static FieldValue FindDelegatedMoaField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:maitres?\s+d['’]ouvrage\s+delegues?|maitre\s+d['’]ouvrage\s+delegue)\s*[:\-]?\s*(?<value>[^\r\n]+(?:\r?\n[^\r\n]+){0,1})",
                @"(?im)(?:developpe(?:\s+par)?|developpeurs?)\s*[:\-]?\s*(?<value>[^\r\n]+(?:\r?\n[^\r\n]+){0,1})"
            };

            return FindField(preferred, fallback,
                new[] { "maitre d'ouvrage delegue", "maitres d'ouvrage delegues", "developpe par", "developpeurs" },
                patterns) ?? EmptyField();
        }

        private static FieldValue FindOpcField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            return FindIntervenantField(preferred, fallback, "opc", "ordonnancement", "pilotage", "coordination");
        }

        private static FieldValue FindAmoHqeField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:amo\s+hqe|assistance\s+a\s+maitrise\s+d['’]ouvrage\s+hqe)\s*[:\-]?\s*(?<value>[^\r\n]+)"
            };

            return FindField(preferred, fallback, new[] { "amo hqe", "assistance a maitrise d'ouvrage hqe" }, patterns) ?? EmptyField();
        }

        private static FieldValue FindConsultationObjectField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:objet de la consultation|objet du marche)\s*[:\-]?\s*(?<value>[^\r\n]+(?:\r?\n[^\r\n]+){0,1})",
                @"(?im)(?<value>consultation restreinte[^\r\n]+lot[^\r\n]+)",
                @"(?im)(?<value>appel d['â€™]offres?[^\r\n]+lot[^\r\n]+)"
            };

            var candidate = FindField(preferred, fallback,
                new[] { "objet de la consultation", "objet du marche", "consultation restreinte", "appel d'offre" },
                patterns);

            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return EmptyField();
            }

            var cleaned = CleanObjectValue(candidate.value);
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return EmptyField();
            }

            return new FieldValue
            {
                value = cleaned,
                source = candidate.source,
                evidence = candidate.evidence,
                confidence = candidate.confidence
            };
        }

        private static FieldValue FindSurfaceTerrainField(IEnumerable<DocumentRecord> preferred, IEnumerable<DocumentRecord> fallback)
        {
            var patterns = new[]
            {
                @"(?im)(?:surface du terrain|superficie du terrain|terrain de)\s*[:\-]?\s*(?<value>[^\r\n]+(?:\r?\n[^\r\n]+){0,1})",
                @"(?im)(?<value>\d[\d\s\.,]*\s*m[²2]?)\s*(?:de\s+terrain|terrain)"
            };

            var candidate = FindField(preferred, fallback,
                new[] { "surface du terrain", "superficie du terrain", "terrain de" },
                patterns);

            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return EmptyField();
            }

            var cleaned = CleanAreaValue("surface_terrain", candidate.value);
            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return EmptyField();
            }

            return new FieldValue
            {
                value = cleaned,
                source = candidate.source,
                evidence = candidate.evidence,
                confidence = candidate.confidence
            };
        }

        private static FieldValue FindPreciseLocationField(IEnumerable<DocumentRecord> docs)
        {
            var patterns = new[]
            {
                @"(?im)(?:situation geographique|localisation|lieu des travaux|lieu d['’]execution|adresse du projet|adresse)\s*[:\-]?\s*(?<value>[^\r\n]+(?:\r?\n[^\r\n]+){0,1})",
                @"(?im)(?:situe(?:e)?\s+(?:a|au|aux)\s+)(?<value>[^\r\n,;]+)",
                @"(?im)(?<value>les?\s+domaines?\s+d['â€™]anfa\s*[-–]?\s*casablanca)"
            };

            var candidate = FindField(docs, docs, null, patterns);
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
                {
                    for (var i = 0; i < doc.clean_lines.Count; i++)
                    {
                        var normalized = Normalize(doc.clean_lines[i]);
                        if (!(normalized.Contains("situation")
                            || normalized.Contains("localisation")
                            || normalized.Contains("adresse")
                            || normalized.Contains("lieu des travaux")
                            || normalized.Contains("lieu d'execution")))
                        {
                            continue;
                        }

                        for (var j = i + 1; j < Math.Min(i + 5, doc.clean_lines.Count); j++)
                        {
                            var direct = CleanWhitespace(doc.clean_lines[j]);
                            if (direct.Length <= 1)
                            {
                                continue;
                            }

                            var window = CleanWhitespace(string.Join(", ", doc.clean_lines.Skip(j).Take(2)));
                            if (LooksLikeLocationValue(window) && !LooksLikeOfficeAddressLocation(window))
                            {
                                return new FieldValue
                                {
                                    value = window,
                                    source = doc.name,
                                    evidence = CleanWhitespace(doc.clean_lines[i] + " " + window),
                                    confidence = "moyenne"
                                };
                            }

                            if (LooksLikeLocationValue(direct) && !LooksLikeOfficeAddressLocation(direct))
                            {
                                return new FieldValue
                                {
                                    value = direct,
                                    source = doc.name,
                                    evidence = CleanWhitespace(doc.clean_lines[i] + " " + direct),
                                    confidence = "moyenne"
                                };
                            }
                        }
                    }
                }

                foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
                {
                    for (var i = 0; i < doc.clean_lines.Count; i++)
                    {
                        var window = CleanWhitespace(string.Join(", ", doc.clean_lines.Skip(i).Take(3)));
                        if (!LooksLikeLocationValue(window) || LooksLikeOfficeAddressLocation(window))
                        {
                            continue;
                        }

                        var normalizedWindow = Normalize(window);
                        if (!(normalizedWindow.Contains("rond point")
                            || (normalizedWindow.Contains("boulevard") && normalizedWindow.Contains("avenue"))
                            || normalizedWindow.Contains("corniche")
                            || normalizedWindow.Contains("ain diab")))
                        {
                            continue;
                        }

                        return new FieldValue
                        {
                            value = window,
                            source = doc.name,
                            evidence = window,
                            confidence = "moyenne"
                        };
                    }
                }

                return EmptyField();
            }

            var cleaned = CleanWhitespace(candidate.value.Replace("\n", ", "));
            if (!LooksLikeLocationValue(cleaned))
            {
                return EmptyField();
            }

            return new FieldValue
            {
                value = cleaned,
                source = candidate.source,
                evidence = candidate.evidence,
                confidence = candidate.confidence
            };
        }

        private static FieldValue FindDetailedConsistanceField(IEnumerable<DocumentRecord> docs)
        {
            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                var scanLimit = Math.Min(doc.clean_lines.Count, 180);
                for (var i = 0; i < scanLimit; i++)
                {
                    foreach (var span in new[] { 3, 5, 8 })
                    {
                        var window = CleanWhitespace(string.Join(" ", doc.clean_lines.Skip(i).Take(span)));
                        if (!LooksLikeDetailedConsistance(window) || LooksLikeConsistanceNoise(window))
                        {
                            continue;
                        }

                        window = CleanConsistanceValue(window);
                        if (string.IsNullOrWhiteSpace(window))
                        {
                            continue;
                        }

                        return new FieldValue
                        {
                            value = window,
                            source = doc.name,
                            evidence = window,
                            confidence = "moyenne"
                        };
                    }
                }
            }

            return EmptyField();
        }

        private static FieldValue NormalizeSimpleField(string key, FieldValue field)
        {
            if (field == null || string.IsNullOrWhiteSpace(field.value))
            {
                return EmptyField();
            }

            string cleaned;
            switch (CanonicalFieldKey(key))
            {
                case "nom projet":
                    cleaned = CleanProjectNameValue(field.value);
                    break;
                case "objet consultation":
                    cleaned = CleanObjectValue(field.value);
                    break;
                case "surface terrain":
                case "superficies globales shob":
                    cleaned = CleanAreaValue(key, field.value);
                    break;
                default:
                    cleaned = CleanWhitespace(field.value);
                    break;
            }

            if (string.IsNullOrWhiteSpace(cleaned))
            {
                return EmptyField();
            }

            return new FieldValue
            {
                value = cleaned,
                source = field.source,
                evidence = field.evidence,
                confidence = string.IsNullOrWhiteSpace(field.confidence) ? "moyenne" : field.confidence
            };
        }

        private static string NormalizeNumericToken(string token)
        {
            if (string.IsNullOrWhiteSpace(token))
            {
                return string.Empty;
            }

            var cleaned = NormalizeAreaText(token).Trim();
            cleaned = Regex.Replace(cleaned, @"\s+", " ");
            if (Regex.IsMatch(cleaned, @"^\d{1,2}[\/\-.]\d{1,2}[\/\-.]\d{2,4}$"))
            {
                return cleaned;
            }

            cleaned = cleaned.Replace(" ", string.Empty);
            if (Regex.IsMatch(cleaned, @"^\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?$"))
            {
                cleaned = Regex.Replace(cleaned, @"(?<=\d)[\.,](?=\d{3}(?:\D|$))", string.Empty);
            }

            return cleaned;
        }

        private static List<string> ExtractComparableNumbers(string value)
        {
            return Regex.Matches(NormalizeAreaText(value ?? string.Empty), @"\d[\d\s,./-]*")
                .Cast<Match>()
                .Select(x => NormalizeNumericToken(x.Value))
                .Where(x => !string.IsNullOrWhiteSpace(x) && x.Any(char.IsDigit))
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .ToList();
        }

        private static List<string> ExtractLevelMarkers(string value)
        {
            var normalized = Normalize(value);
            var results = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (string.IsNullOrWhiteSpace(normalized))
            {
                return results.ToList();
            }

            if (normalized.Contains("sous-sol") || normalized.Contains("sous sol"))
            {
                results.Add("sous-sol");
            }
            if (normalized.Contains("rdj") || normalized.Contains("rez de jardin"))
            {
                results.Add("rdj");
            }
            if (normalized.Contains("rdc") || normalized.Contains("rez de chaussee"))
            {
                results.Add("rdc");
            }
            if (normalized.Contains("attique"))
            {
                results.Add("attique");
            }

            foreach (Match match in Regex.Matches(normalized, @"\br[+-]\d+\b"))
            {
                results.Add(match.Value);
            }

            return results.OrderBy(x => x, StringComparer.OrdinalIgnoreCase).ToList();
        }

        private static bool EvidenceSupportsNumericField(FieldValue field)
        {
            if (field == null || string.IsNullOrWhiteSpace(field.value))
            {
                return false;
            }

            var valueNumbers = ExtractComparableNumbers(field.value);
            var evidenceNumbers = ExtractComparableNumbers(field.evidence ?? string.Empty);
            if (!valueNumbers.Any() || !evidenceNumbers.Any())
            {
                return false;
            }

            return valueNumbers.Intersect(evidenceNumbers, StringComparer.OrdinalIgnoreCase).Any();
        }

        private static bool EvidenceSupportsConsistanceField(FieldValue field)
        {
            if (field == null || string.IsNullOrWhiteSpace(field.value))
            {
                return false;
            }

            var valueLevels = ExtractLevelMarkers(field.value);
            if (!valueLevels.Any())
            {
                return true;
            }

            var evidenceLevels = ExtractLevelMarkers(field.evidence ?? string.Empty);
            if (!evidenceLevels.Any())
            {
                return false;
            }

            return valueLevels.Intersect(evidenceLevels, StringComparer.OrdinalIgnoreCase).Any();
        }

        private static bool IsSuspectCriticalField(string key, FieldValue field)
        {
            if (field == null || string.IsNullOrWhiteSpace(field.value))
            {
                return true;
            }

            switch (CanonicalFieldKey(key))
            {
                case "surface terrain":
                case "superficies globales shob":
                    return !EvidenceSupportsNumericField(field);
                case "duree previsionnelle travaux":
                case "delai validite offres":
                    return !ContainsDurationUnit(field.value) || !EvidenceSupportsNumericField(field);
                case "date limite remise offres":
                    return !LooksLikeOfferDeadline(field.value);
                case "consistance projet":
                    return !EvidenceSupportsConsistanceField(field);
                default:
                    return false;
            }
        }

        private static bool LooksLikeNatureMarcheValue(string value)
        {
            return !string.IsNullOrWhiteSpace(value)
                && ContainsAnyNormalized(value, "marche", "consultation", "restreinte", "ouverte", "allotissement", "lot", "forfait");
        }

        private static bool LooksLikeGuaranteeValue(string value)
        {
            return !string.IsNullOrWhiteSpace(value)
                && ContainsAnyNormalized(value, "garantie", "caution", "cautionnement", "retenue", "%");
        }

        private static bool LooksLikePaymentValue(string value)
        {
            return !string.IsNullOrWhiteSpace(value)
                && ContainsAnyNormalized(value, "paiement", "reglement", "mandatement", "decompte", "acomptes", "jours");
        }

        private static void NormalizeContractFields(DossierSchema schema)
        {
            EnsureContractFields(schema);

            FieldValue value;
            if (schema.conditions_contractuelles_majeures.TryGetValue("nature_forme_marche", out value)
                && value != null
                && !string.IsNullOrWhiteSpace(value.value)
                && !LooksLikeNatureMarcheValue(value.value))
            {
                schema.conditions_contractuelles_majeures["nature_forme_marche"] = EmptyField();
            }

            if (schema.conditions_contractuelles_majeures.TryGetValue("retenues_garantie_cautions", out value)
                && value != null
                && !string.IsNullOrWhiteSpace(value.value)
                && !LooksLikeGuaranteeValue(value.value))
            {
                schema.conditions_contractuelles_majeures["retenues_garantie_cautions"] = EmptyField();
            }

            if (schema.conditions_contractuelles_majeures.TryGetValue("modalites_delais_paiement", out value)
                && value != null
                && !string.IsNullOrWhiteSpace(value.value)
                && !LooksLikePaymentValue(value.value))
            {
                schema.conditions_contractuelles_majeures["modalites_delais_paiement"] = EmptyField();
            }
        }

        private static void NormalizeGeneralIdentityFields(DossierSchema schema, IEnumerable<DocumentRecord> generalDocs, IEnumerable<DocumentRecord> detailDocs)
        {
            FieldValue currentProjectName;
            schema.informations_generales.TryGetValue("nom_projet", out currentProjectName);
            currentProjectName = NormalizeSimpleField("nom_projet", currentProjectName);
            var inferredProjectNameValue = InferProjectNameFromContext(schema.dossier, generalDocs.Concat(detailDocs));
            var inferredProjectName = string.IsNullOrWhiteSpace(inferredProjectNameValue)
                ? EmptyField()
                : new FieldValue
                {
                    value = inferredProjectNameValue,
                    source = "nom du dossier / noms de fichiers",
                    evidence = inferredProjectNameValue,
                    confidence = "faible"
                };
            var explicitProjectName = FindProjectNameField(schema.dossier, generalDocs.Concat(detailDocs));
            var currentMatchesIntervenant = (schema.intervenants_principaux ?? new Dictionary<string, FieldValue>())
                .Values
                .Any(x => x != null && !string.IsNullOrWhiteSpace(x.value) && currentProjectName != null && !string.IsNullOrWhiteSpace(currentProjectName.value) && AreFieldValuesCompatible(x.value, currentProjectName.value));
            if ((currentProjectName == null || string.IsNullOrWhiteSpace(currentProjectName.value))
                && explicitProjectName != null
                && !string.IsNullOrWhiteSpace(explicitProjectName.value))
            {
                currentProjectName = explicitProjectName;
            }
            else if (currentMatchesIntervenant
                && inferredProjectName != null
                && !string.IsNullOrWhiteSpace(inferredProjectName.value))
            {
                currentProjectName = inferredProjectName;
            }
            else if (explicitProjectName != null
                && !string.IsNullOrWhiteSpace(explicitProjectName.value)
                && !AreFieldValuesCompatible(currentProjectName.value, explicitProjectName.value))
            {
                if (currentMatchesIntervenant || !string.Equals(currentProjectName.confidence, "elevee", StringComparison.OrdinalIgnoreCase))
                {
                    currentProjectName = explicitProjectName;
                }
            }
            schema.informations_generales["nom_projet"] = currentProjectName ?? EmptyField();

            FieldValue currentObject;
            schema.informations_generales.TryGetValue("objet_consultation", out currentObject);
            schema.informations_generales["objet_consultation"] = NormalizeSimpleField("objet_consultation", currentObject);

            FieldValue currentLocation;
            schema.informations_generales.TryGetValue("situation_geographique", out currentLocation);
            if (currentLocation != null && !string.IsNullOrWhiteSpace(currentLocation.value) && !LooksLikeLocationValue(currentLocation.value))
            {
                currentLocation = EmptyField();
            }
            var preciseLocation = FindPreciseLocationField(generalDocs.Concat(detailDocs));
            var locationChoice = ChooseBetterLocation(currentLocation, preciseLocation);
            if (locationChoice != null && !ReferenceEquals(locationChoice, currentLocation) && currentLocation != null && !string.IsNullOrWhiteSpace(currentLocation.value) && !string.IsNullOrWhiteSpace(preciseLocation.value) && CanonicalFieldKey(currentLocation.value) != CanonicalFieldKey(preciseLocation.value))
            {
                AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "localisation", new[] { currentLocation, preciseLocation });
            }
            schema.informations_generales["situation_geographique"] = locationChoice ?? EmptyField();

            FieldValue currentConsistance;
            schema.informations_generales.TryGetValue("consistance_projet", out currentConsistance);
            if (currentConsistance != null && !string.IsNullOrWhiteSpace(currentConsistance.value))
            {
                currentConsistance = new FieldValue
                {
                    value = CleanConsistanceValue(currentConsistance.value),
                    source = currentConsistance.source,
                    evidence = currentConsistance.evidence,
                    confidence = currentConsistance.confidence
                };
                if (string.IsNullOrWhiteSpace(currentConsistance.value))
                {
                    currentConsistance = EmptyField();
                }
            }
            if (currentConsistance != null && !string.IsNullOrWhiteSpace(currentConsistance.value) && IsSuspectCriticalField("consistance_projet", currentConsistance))
            {
                currentConsistance = EmptyField();
            }
            var detailedConsistance = FindDetailedConsistanceField(generalDocs.Concat(detailDocs));
            var consistanceChoice = ChooseMoreDetailedConsistance(currentConsistance, detailedConsistance);
            var scopedConsistance = FindScopedConsistanceField(generalDocs.Concat(detailDocs));
            consistanceChoice = ChooseMoreDetailedConsistance(consistanceChoice, scopedConsistance);
            schema.informations_generales["consistance_projet"] = consistanceChoice ?? EmptyField();

            if (currentProjectName != null
                && !string.IsNullOrWhiteSpace(currentProjectName.value)
                && consistanceChoice != null
                && !string.IsNullOrWhiteSpace(consistanceChoice.value)
                && Normalize(consistanceChoice.value).Contains("siege social")
                && !Normalize(currentProjectName.value).Contains("siege social"))
            {
                var tokenCount = CanonicalFieldKey(currentProjectName.value)
                    .Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries)
                    .Length;
                if (tokenCount <= 2)
                {
                    currentProjectName = new FieldValue
                    {
                        value = "SIEGE SOCIAL " + currentProjectName.value,
                        source = currentProjectName.source,
                        evidence = currentProjectName.evidence,
                        confidence = currentProjectName.confidence
                    };
                    schema.informations_generales["nom_projet"] = currentProjectName;
                }
            }

            FieldValue currentTerrain;
            schema.informations_generales.TryGetValue("surface_terrain", out currentTerrain);
            currentTerrain = NormalizeSimpleField("surface_terrain", currentTerrain);
            if (currentTerrain != null && !string.IsNullOrWhiteSpace(currentTerrain.value) && IsSuspectCriticalField("surface_terrain", currentTerrain))
            {
                currentTerrain = EmptyField();
            }
            var strictTerrain = FindSurfaceTerrainField(generalDocs, generalDocs.Concat(detailDocs));
            schema.informations_generales["surface_terrain"] = strictTerrain != null && !string.IsNullOrWhiteSpace(strictTerrain.value)
                ? strictTerrain
                : currentTerrain ?? EmptyField();

            FieldValue currentShob;
            schema.informations_generales.TryGetValue("superficies_globales_shob", out currentShob);
            currentShob = NormalizeSimpleField("superficies_globales_shob", currentShob);
            if (currentShob != null && !string.IsNullOrWhiteSpace(currentShob.value) && IsSuspectCriticalField("superficies_globales_shob", currentShob))
            {
                currentShob = EmptyField();
            }
            var strictShob = FindField(generalDocs, generalDocs.Concat(detailDocs),
                new[] { "shob", "surface shob", "superficies globales" },
                new[] { @"(?im)(?:shob|surface shob|superficie globale|superficies globales)\s*[:\-]?\s*(?<value>[^\r\n]+)" });
            strictShob = NormalizeSimpleField("superficies_globales_shob", strictShob);
            if (strictShob != null && !string.IsNullOrWhiteSpace(strictShob.value))
            {
                schema.informations_generales["superficies_globales_shob"] = strictShob;
            }
            else
            {
                schema.informations_generales["superficies_globales_shob"] = currentShob ?? EmptyField();
            }

            schema.informations_generales.TryGetValue("objet_consultation", out currentObject);
            if (currentObject != null
                && !string.IsNullOrWhiteSpace(currentObject.value)
                && consistanceChoice != null
                && !string.IsNullOrWhiteSpace(consistanceChoice.value)
                && LooksLikePartialConsultationScope(currentObject.value)
                && LooksLikeDetailedConsistance(consistanceChoice.value))
            {
                var message = "Le perimetre de la consultation semble porter sur une partie du projet, tandis que la consistance decrit l'operation globale.";
                if (!schema.points_de_vigilance.Any(x => CanonicalFieldKey(x) == CanonicalFieldKey(message)))
                {
                    schema.points_de_vigilance.Add(message);
                }
            }
        }

        private static void NormalizeCalendarFields(DossierSchema schema, IEnumerable<DocumentRecord> generalDocs, IEnumerable<DocumentRecord> allDocs)
        {
            EnsureCalendarFields(schema);
            var strictDuration = FindStrictDurationField(generalDocs, allDocs);
            var strictValidity = FindStrictOfferValidityField(generalDocs, allDocs);
            var strictDeadline = FindOfferDeadlineField(generalDocs, allDocs);

            FieldValue currentDuration;
            schema.calendrier_validite.TryGetValue("duree_previsionnelle_travaux", out currentDuration);
            if ((currentDuration == null || string.IsNullOrWhiteSpace(currentDuration.value) || LooksLikeDateOnly(currentDuration.value) || !ContainsDurationUnit(currentDuration.value) || IsSuspectCriticalField("duree_previsionnelle_travaux", currentDuration))
                && strictDuration != null
                && !string.IsNullOrWhiteSpace(strictDuration.value))
            {
                schema.calendrier_validite["duree_previsionnelle_travaux"] = strictDuration;
            }
            else if (currentDuration != null && !string.IsNullOrWhiteSpace(currentDuration.value) && !ContainsDurationUnit(currentDuration.value))
            {
                schema.calendrier_validite["duree_previsionnelle_travaux"] = EmptyField();
            }

            FieldValue currentValidity;
            schema.calendrier_validite.TryGetValue("delai_validite_offres", out currentValidity);
            if (currentValidity != null && !string.IsNullOrWhiteSpace(currentValidity.value) && !IsSuspectCriticalField("delai_validite_offres", currentValidity) && LooksLikeOfferDeadline(currentValidity.value))
            {
                if (strictDeadline != null && !string.IsNullOrWhiteSpace(strictDeadline.value))
                {
                    schema.calendrier_validite["date_limite_remise_offres"] = strictDeadline;
                }
                else
                {
                    schema.calendrier_validite["date_limite_remise_offres"] = currentValidity;
                }

                if (strictValidity != null && !string.IsNullOrWhiteSpace(strictValidity.value))
                {
                    schema.calendrier_validite["delai_validite_offres"] = strictValidity;
                }
                else
                {
                    schema.calendrier_validite["delai_validite_offres"] = EmptyField();
                    var message = "Une date limite de remise des offres a ete detectee sans delai explicite de validite des offres.";
                    if (!schema.zones_d_ambiguite.Any(x => CanonicalFieldKey(x) == CanonicalFieldKey(message)))
                    {
                        schema.zones_d_ambiguite.Add(message);
                    }
                }
            }
            else if ((currentValidity == null || string.IsNullOrWhiteSpace(currentValidity.value) || IsSuspectCriticalField("delai_validite_offres", currentValidity)) && strictValidity != null && !string.IsNullOrWhiteSpace(strictValidity.value))
            {
                schema.calendrier_validite["delai_validite_offres"] = strictValidity;
            }
            else if (currentValidity != null
                && !string.IsNullOrWhiteSpace(currentValidity.value)
                && !ContainsDurationUnit(currentValidity.value)
                && !LooksLikeOfferDeadline(currentValidity.value))
            {
                schema.calendrier_validite["delai_validite_offres"] = EmptyField();
            }

            FieldValue currentDeadline;
            schema.calendrier_validite.TryGetValue("date_limite_remise_offres", out currentDeadline);
            if ((currentDeadline == null || string.IsNullOrWhiteSpace(currentDeadline.value) || IsSuspectCriticalField("date_limite_remise_offres", currentDeadline)) && strictDeadline != null && !string.IsNullOrWhiteSpace(strictDeadline.value))
            {
                schema.calendrier_validite["date_limite_remise_offres"] = strictDeadline;
            }
            else if (currentDeadline != null && !string.IsNullOrWhiteSpace(currentDeadline.value) && !LooksLikeOfferDeadline(currentDeadline.value))
            {
                schema.calendrier_validite["date_limite_remise_offres"] = EmptyField();
            }
        }

        private static bool HasFieldValue(Dictionary<string, FieldValue> fields, string key)
        {
            FieldValue value;
            return fields != null
                && fields.TryGetValue(key, out value)
                && value != null
                && !string.IsNullOrWhiteSpace(value.value);
        }

        private static void BackfillCriticalFields(DossierSchema schema, IEnumerable<DocumentRecord> identityDocs, IEnumerable<DocumentRecord> contractDocs, IEnumerable<DocumentRecord> detailDocs, IEnumerable<DocumentRecord> allDocs)
        {
            EnsureCalendarFields(schema);
            EnsureContractFields(schema);
            OverrideFieldIfBetter(schema.informations_generales, "nom_projet",
                FindProjectNameField(schema.dossier, identityDocs.Concat(contractDocs).Concat(allDocs)));

            var consultationObject = FindConsultationObjectField(contractDocs, allDocs);
            if (consultationObject != null && !string.IsNullOrWhiteSpace(consultationObject.value))
            {
                schema.informations_generales["objet_consultation"] = consultationObject;
            }

            OverrideFieldIfBetter(schema.informations_generales, "situation_geographique",
                FindField(identityDocs, allDocs, new[] { "situation geographique", "localisation", "lieu des travaux", "lieu d'execution" },
                    new[] { @"(?im)(?:situation geographique|localisation|lieu des travaux|lieu d'execution)\s*[:\-]?\s*(?<value>[^\r\n]+)" }));

            OverrideFieldIfBetter(schema.informations_generales, "consistance_projet",
                FindField(identityDocs, detailDocs.Concat(allDocs), new[] { "consistance du projet", "presentation du projet", "description du projet", "typologie des batiments" },
                    new[] { @"(?im)(?:consistance du projet|presentation du projet|description du projet|typologie des batiments)\s*[:\-]?\s*(?<value>[^\r\n]+)" }));

            OverrideFieldIfBetter(schema.informations_generales, "surface_terrain",
                FindSurfaceTerrainField(identityDocs, allDocs));

            OverrideFieldIfBetter(schema.informations_generales, "superficies_globales_shob",
                FindField(identityDocs, allDocs, new[] { "shob", "surface shob", "superficies globales" },
                    new[] { @"(?im)(?:shob|surface shob|superficie globale|superficies globales)\s*[:\-]?\s*(?<value>[^\r\n]+)" }));

            OverrideFieldIfBetter(schema.conditions_contractuelles_majeures, "nature_forme_marche",
                FindField(contractDocs, allDocs, new[] { "forme du marche", "nature du marche", "allotissement" },
                    new[] { @"(?im)(?:forme du marche|nature du marche|allotissement)\s*[:\-]?\s*(?<value>[^\r\n]+)" }));

            OverrideFieldIfBetter(schema.conditions_contractuelles_majeures, "retenues_garantie_cautions",
                FindField(contractDocs, allDocs, new[] { "retenue de garantie", "garantie a premiere demande", "caution", "cautionnement" },
                    new[] { @"(?im)(?:retenue de garantie|garantie a premiere demande|caution(?:nement)?)\s*[:\-]?\s*(?<value>[^\r\n]+)" }));

            OverrideFieldIfBetter(schema.conditions_contractuelles_majeures, "modalites_delais_paiement",
                FindField(contractDocs, allDocs, new[] { "modalites de paiement", "delais de paiement", "paiement" },
                    new[] { @"(?im)(?:modalites de paiement|delais de paiement|paiement)\s*[:\-]?\s*(?<value>[^\r\n]+)" }));

            OverrideFieldIfBetter(schema.conditions_contractuelles_majeures, "assurance_trc",
                FindAssuranceTrcField(contractDocs, allDocs));

            OverrideFieldIfBetter(schema.calendrier_validite, "date_limite_remise_offres",
                FindOfferDeadlineField(contractDocs, allDocs));
        }

        private static void PruneSchemaAlerts(DossierSchema schema)
        {
            var finalLocation = FieldText(schema.informations_generales["situation_geographique"]);
            var finalObject = FieldText(schema.informations_generales["objet_consultation"]);
            var finalConsistance = FieldText(schema.informations_generales["consistance_projet"]);

            schema.zones_d_ambiguite = (schema.zones_d_ambiguite ?? new List<string>())
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .Where(x =>
                {
                    var normalized = Normalize(x);
                    if ((normalized.Contains("maitrise d'ouvrage") || normalized.Contains("maitre d'ouvrage") || normalized.Contains("moa"))
                        && (normalized.Contains("wilaya")
                            || normalized.Contains("prefecture")
                            || normalized.Contains("province")
                            || normalized.Contains("region")
                            || normalized.Contains("arrondissement")
                            || normalized.Contains("royaume du maroc")))
                    {
                        return false;
                    }

                    if ((normalized.Contains("bet technique") || normalized.Contains("bet fluides") || normalized.Contains("bureau d'etudes techniques") || normalized.Contains("bureau d'etudes fluides"))
                        && (normalized.Contains("amodev")
                            || normalized.Contains("opc")
                            || normalized.Contains("ordonnancement")
                            || normalized.Contains("pilotage")
                            || normalized.Contains("coordination")
                            || normalized.Contains("directeur de projets")
                            || normalized.Contains("amo hqe")))
                    {
                        return false;
                    }
                    if (normalized.Contains("maitrise d'ouvrage") && (normalized.Contains("maitre d ouvrage") || normalized.Contains("maitre d€ouvrage")))
                    {
                        return false;
                    }

                    if ((normalized.Contains("objet du projet") || normalized.Contains("objet consultation") || normalized.Contains("consistance du projet"))
                        && LooksLikePartialConsultationScope(finalObject)
                        && LooksLikeDetailedConsistance(finalConsistance))
                    {
                        return false;
                    }

                    return true;
                })
                .GroupBy(CanonicalFieldKey)
                .Select(group => group.First())
                .ToList();

            schema.points_de_vigilance = (schema.points_de_vigilance ?? new List<string>())
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .Where(x =>
                {
                    var normalized = Normalize(x);
                    if ((normalized.Contains("maitrise d'ouvrage") || normalized.Contains("maitre d'ouvrage") || normalized.Contains("moa"))
                        && (normalized.Contains("wilaya")
                            || normalized.Contains("prefecture")
                            || normalized.Contains("province")
                            || normalized.Contains("region")
                            || normalized.Contains("arrondissement")
                            || normalized.Contains("royaume du maroc")))
                    {
                        return false;
                    }

                    if ((normalized.Contains("bet technique") || normalized.Contains("bet fluides") || normalized.Contains("bureau d'etudes techniques") || normalized.Contains("bureau d'etudes fluides"))
                        && (normalized.Contains("amodev")
                            || normalized.Contains("opc")
                            || normalized.Contains("ordonnancement")
                            || normalized.Contains("pilotage")
                            || normalized.Contains("coordination")
                            || normalized.Contains("directeur de projets")
                            || normalized.Contains("amo hqe")))
                    {
                        return false;
                    }

                    if ((normalized.Contains("absence d'information") || normalized.Contains("absence d'informations") || normalized.Contains("non renseigne")))
                    {
                        if ((normalized.Contains("conditions contractuelles") || normalized.Contains("modalites de paiement") || normalized.Contains("retenue de garantie"))
                            && (HasFieldValue(schema.conditions_contractuelles_majeures, "nature_forme_marche")
                                || HasFieldValue(schema.conditions_contractuelles_majeures, "retenues_garantie_cautions")
                                || HasFieldValue(schema.conditions_contractuelles_majeures, "modalites_delais_paiement")))
                        {
                            return false;
                        }

                        if ((normalized.Contains("superficies") || normalized.Contains("shob") || normalized.Contains("shon"))
                            && HasFieldValue(schema.informations_generales, "superficies_globales_shob"))
                        {
                            return false;
                        }

                        if ((normalized.Contains("bet technique") || normalized.Contains("bet fluides"))
                            && HasFieldValue(schema.intervenants_principaux, "bet_technique_fluides"))
                        {
                            return false;
                        }

                        if (normalized.Contains("bet securite") && HasFieldValue(schema.intervenants_principaux, "bet_securite_incendie"))
                        {
                            return false;
                        }

                        if (normalized.Contains("bureau de controle") && HasFieldValue(schema.intervenants_principaux, "bureau_controle"))
                        {
                            return false;
                        }

                        if (normalized.Contains("duree previsionnelle des travaux") && HasFieldValue(schema.calendrier_validite, "duree_previsionnelle_travaux"))
                        {
                            return false;
                        }

                        if (normalized.Contains("delai de validite des offres") && HasFieldValue(schema.calendrier_validite, "delai_validite_offres"))
                        {
                            return false;
                        }
                    }

                    if ((normalized.Contains("bet technique") || normalized.Contains("bet fluides"))
                        && HasFieldValue(schema.intervenants_principaux, "bet_technique_fluides")
                        && (normalized.Contains("pas explicitement")
                            || normalized.Contains("pas clairement")
                            || normalized.Contains("n'est pas explicitement")
                            || normalized.Contains("n'est pas clairement")
                            || normalized.Contains("non identifie")
                            || normalized.Contains("non renseigne")))
                    {
                        return false;
                    }

                    if ((normalized.Contains("maitrise d'ouvrage") || normalized.Contains("maitre d'ouvrage") || normalized.Contains("moa"))
                        && HasFieldValue(schema.intervenants_principaux, "maitrise_ouvrage")
                        && (normalized.Contains("pas explicitement")
                            || normalized.Contains("pas clairement")
                            || normalized.Contains("n'est pas explicitement")
                            || normalized.Contains("n'est pas clairement")
                            || normalized.Contains("non identifie")
                            || normalized.Contains("non renseigne")))
                    {
                        return false;
                    }

                    if (normalized.Contains("protection incendie") && normalized.Contains("pas developpee"))
                    {
                        var hasProtectionContent =
                            (schema.protection_incendie_desenfumage["reseaux_incendie"] ?? new List<Snippet>()).Any()
                            || (schema.protection_incendie_desenfumage["moyens_secours"] ?? new List<Snippet>()).Any()
                            || (schema.protection_incendie_desenfumage["systemes_desenfumage"] ?? new List<Snippet>()).Any();
                        if (hasProtectionContent)
                        {
                            return false;
                        }
                    }

                    return true;
                })
                .GroupBy(CanonicalFieldKey)
                .Select(group => group.First())
                .ToList();
        }

        private static void AuditIntervenantAmbiguities(DossierSchema schema, IEnumerable<DocumentRecord> preferredDocs, IEnumerable<DocumentRecord> fallbackDocs)
        {
            var docs = preferredDocs.Concat(fallbackDocs).ToList();
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "maitrise d'ouvrage", CollectIntervenantCandidates(docs, "maitre d'ouvrage", "maitrise d'ouvrage", "moa", "client", "promoteur"));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "architecte / maitrise d'oeuvre", CollectIntervenantCandidates(docs, "maitre d'oeuvre", "maitrise d'oeuvre", "moe", "architecte", "architectes"));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "BET technique / fluides", CollectIntervenantCandidates(docs, "bet technique", "bet fluides", "bureau d'etudes techniques", "bureau d'etudes fluides", "bet cvc"));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "BET structure", CollectIntervenantCandidates(docs, "bet structure", "bureau d'etudes structure"));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "BET securite incendie", CollectIntervenantCandidates(docs, "bet securite incendie", "bet securite", "bet ssi", "bureau d'etudes securite incendie"));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "bureau de controle", CollectIntervenantCandidates(docs, "bureau de controle", "controle technique"));
        }

        private static void AuditGeneralIdentityAmbiguities(DossierSchema schema, IEnumerable<DocumentRecord> identityDocs, IEnumerable<DocumentRecord> detailDocs, IEnumerable<DocumentRecord> allDocs)
        {
            var identityScope = identityDocs.Concat(detailDocs).Concat(allDocs).ToList();
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "localisation",
                CollectFieldCandidates(identityScope,
                    new[] { "situation geographique", "localisation", "lieu des travaux", "lieu d'execution" },
                    new[] { @"(?im)(?:situation geographique|localisation|lieu des travaux|lieu d'execution)\s*[:\-]?\s*(?<value>[^\r\n]+)" })
                    .Where(x => LooksLikeLocationValue(x.value)));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "consistance du projet",
                CollectFieldCandidates(identityScope,
                    new[] { "consistance du projet", "presentation du projet", "description du projet", "typologie des batiments" },
                    new[] { @"(?im)(?:consistance du projet|presentation du projet|description du projet|typologie des batiments)\s*[:\-]?\s*(?<value>[^\r\n]+)" }));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "superficies globales shob",
                CollectFieldCandidates(identityScope,
                    new[] { "shob", "surface shob", "superficies globales" },
                    new[] { @"(?im)(?:shob|surface shob|superficie globale|superficies globales)\s*[:\-]?\s*(?<value>[^\r\n]+)" })
                    .Where(x => !string.IsNullOrWhiteSpace(CleanAreaValue("superficies_globales_shob", x.value))));
            AddAmbiguityIfNeeded(schema.zones_d_ambiguite, "surface du terrain",
                CollectFieldCandidates(identityScope,
                    new[] { "surface du terrain", "superficie du terrain", "terrain de" },
                    new[] { @"(?im)(?:surface du terrain|superficie du terrain|terrain de)\s*[:\-]?\s*(?<value>[^\r\n]+(?:\r?\n[^\r\n]+){0,1})" })
                    .Where(x => !string.IsNullOrWhiteSpace(CleanAreaValue("surface_terrain", x.value))));
        }

        private static List<Snippet> FindSnippets(IEnumerable<DocumentRecord> docs, params string[] keywords)
        {
            var snippets = new List<Snippet>();
            var seen = new HashSet<string>();

            foreach (var doc in docs ?? Enumerable.Empty<DocumentRecord>())
            {
                for (var i = 0; i < doc.clean_lines.Count; i++)
                {
                    var windowParts = new List<string> { doc.clean_lines[i] };
                    if (i + 1 < doc.clean_lines.Count) windowParts.Add(doc.clean_lines[i + 1]);
                    if (i + 2 < doc.clean_lines.Count) windowParts.Add(doc.clean_lines[i + 2]);
                    var text = CleanWhitespace(string.Join(" ", windowParts));
                    var normalized = Normalize(text);
                    if (keywords.Any(k => Regex.IsMatch(normalized, k)))
                    {
                        var key = Normalize(text);
                        if (text.Length > 18 && seen.Add(key))
                        {
                            snippets.Add(new Snippet { text = text, source = doc.name });
                        }
                    }
                    if (snippets.Count >= 3) return snippets;
                }
            }

            return snippets;
        }

        private static void AddField(Dictionary<string, FieldValue> target, string key, FieldValue value, List<string> missing, string prefix)
        {
            target[key] = value ?? EmptyField();
            if (string.IsNullOrWhiteSpace(target[key].value))
            {
                missing.Add(prefix + "." + key);
            }
        }

        private static void AddTopic(Dictionary<string, List<Snippet>> target, string key, IEnumerable<DocumentRecord> docs, params string[] keywords)
        {
            target[key] = FindSnippets(docs, keywords);
        }

        private static void EnsureIntervenantFields(DossierSchema schema)
        {
            var keys = new[]
            {
                "maitrise_ouvrage",
                "maitrise_ouvrage_deleguee",
                "maitrise_oeuvre_architectes",
                "bet_technique_fluides",
                "bet_structure",
                "bet_securite_incendie",
                "bureau_controle",
                "opc",
                "amo_hqe"
            };

            foreach (var key in keys)
            {
                if (!schema.intervenants_principaux.ContainsKey(key))
                {
                    schema.intervenants_principaux[key] = EmptyField();
                }
            }
        }

        private static void EnsureCalendarFields(DossierSchema schema)
        {
            var keys = new[]
            {
                "duree_previsionnelle_travaux",
                "delai_validite_offres",
                "date_limite_remise_offres"
            };

            foreach (var key in keys)
            {
                if (!schema.calendrier_validite.ContainsKey(key))
                {
                    schema.calendrier_validite[key] = EmptyField();
                }
            }
        }

        private static void EnsureContractFields(DossierSchema schema)
        {
            var keys = new[]
            {
                "nature_forme_marche",
                "retenues_garantie_cautions",
                "modalites_delais_paiement",
                "assurance_trc"
            };

            foreach (var key in keys)
            {
                if (!schema.conditions_contractuelles_majeures.ContainsKey(key))
                {
                    schema.conditions_contractuelles_majeures[key] = EmptyField();
                }
            }
        }

        private static void OverrideFieldIfBetter(Dictionary<string, FieldValue> block, string key, FieldValue candidate)
        {
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return;
            }

            FieldValue current;
            if (!block.TryGetValue(key, out current) || current == null || string.IsNullOrWhiteSpace(current.value))
            {
                block[key] = candidate;
                return;
            }

            if (CanonicalFieldKey(current.value) == CanonicalFieldKey(candidate.value))
            {
                return;
            }

            if (IsSuspectCriticalField(key, current))
            {
                block[key] = candidate;
                return;
            }

            if (string.Equals(current.confidence, "faible", StringComparison.OrdinalIgnoreCase)
                || string.Equals(current.confidence, "non_trouve", StringComparison.OrdinalIgnoreCase))
            {
                block[key] = candidate;
            }
        }

        private static void PreferRcIntervenantCandidate(Dictionary<string, FieldValue> block, string key, FieldValue candidate)
        {
            if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
            {
                return;
            }

            FieldValue current;
            if (!block.TryGetValue(key, out current) || current == null || string.IsNullOrWhiteSpace(current.value))
            {
                block[key] = candidate;
                return;
            }

            var currentType = DetectTypeFromSource(current.source);
            var candidateType = DetectTypeFromSource(candidate.source);
            if (!string.Equals(candidateType, "rc", StringComparison.OrdinalIgnoreCase))
            {
                return;
            }

            if (!string.Equals(currentType, "rc", StringComparison.OrdinalIgnoreCase))
            {
                block[key] = candidate;
            }
        }

        private static void NormalizeIntervenantsBlock(DossierSchema schema, IEnumerable<DocumentRecord> preferredDocs, IEnumerable<DocumentRecord> fallbackDocs)
        {
            EnsureIntervenantFields(schema);

            var preferred = (preferredDocs ?? Enumerable.Empty<DocumentRecord>())
                .OrderByDescending(x => string.Equals(x.type_document, "rc", StringComparison.OrdinalIgnoreCase))
                .ThenByDescending(x => IsTechnicalDocumentType(x.type_document))
                .ToList();
            var fallback = (fallbackDocs ?? Enumerable.Empty<DocumentRecord>())
                .OrderByDescending(x => string.Equals(x.type_document, "rc", StringComparison.OrdinalIgnoreCase))
                .ThenByDescending(x => IsTechnicalDocumentType(x.type_document))
                .ToList();

            FieldValue legacyBet;
            if (schema.intervenants_principaux.TryGetValue("bet", out legacyBet)
                && legacyBet != null
                && !string.IsNullOrWhiteSpace(legacyBet.value)
                && ContainsAnyNormalized(legacyBet.value, "technique", "fluides", "fluide", "cvc", "plomberie"))
            {
                OverrideFieldIfBetter(schema.intervenants_principaux, "bet_technique_fluides", NormalizeIntervenantFieldValue("bet_technique_fluides", legacyBet));
            }

            foreach (var key in schema.intervenants_principaux.Keys.ToList())
            {
                schema.intervenants_principaux[key] = NormalizeIntervenantFieldValue(key, schema.intervenants_principaux[key]);
            }

            var moaCandidate = NormalizeIntervenantFieldValue("maitrise_ouvrage", FindIntervenantField(preferred, fallback, "maitre d'ouvrage", "maitrise d'ouvrage", "moa", "client", "promoteur"));
            var moaDelegueeCandidate = NormalizeIntervenantFieldValue("maitrise_ouvrage_deleguee", FindDelegatedMoaField(preferred, fallback));
            var moeCandidate = NormalizeIntervenantFieldValue("maitrise_oeuvre_architectes", FindIntervenantField(preferred, fallback, "maitre d'oeuvre", "maitrise d'oeuvre", "moe", "architecte", "architectes"));
            var betFluidesCandidate = NormalizeIntervenantFieldValue("bet_technique_fluides", FindIntervenantField(preferred, fallback, "bet technique", "bet fluides", "bureau d'etudes techniques", "bureau d'etudes fluides", "bet cvc"));
            var betStructureCandidate = NormalizeIntervenantFieldValue("bet_structure", FindIntervenantField(preferred, fallback, "bet structure", "bureau d'etudes structure"));
            var betIncendieCandidate = NormalizeIntervenantFieldValue("bet_securite_incendie", FindIntervenantField(preferred, fallback, "bet securite incendie", "bet securite", "bet ssi", "bureau d'etudes securite incendie"));
            var controleCandidate = NormalizeIntervenantFieldValue("bureau_controle", FindIntervenantField(preferred, fallback, "bureau de controle", "controle technique"));
            var opcCandidate = NormalizeIntervenantFieldValue("opc", FindOpcField(preferred, fallback));
            var amoHqeCandidate = NormalizeIntervenantFieldValue("amo_hqe", FindAmoHqeField(preferred, fallback));

            OverrideFieldIfBetter(schema.intervenants_principaux, "maitrise_ouvrage", moaCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "maitrise_ouvrage_deleguee", moaDelegueeCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "maitrise_oeuvre_architectes", moeCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "bet_technique_fluides", betFluidesCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "bet_structure", betStructureCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "bet_securite_incendie", betIncendieCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "bureau_controle", controleCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "opc", opcCandidate);
            OverrideFieldIfBetter(schema.intervenants_principaux, "amo_hqe", amoHqeCandidate);

            PreferRcIntervenantCandidate(schema.intervenants_principaux, "maitrise_ouvrage", moaCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "maitrise_ouvrage_deleguee", moaDelegueeCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "maitrise_oeuvre_architectes", moeCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "bet_technique_fluides", betFluidesCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "bet_structure", betStructureCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "bet_securite_incendie", betIncendieCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "bureau_controle", controleCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "opc", opcCandidate);
            PreferRcIntervenantCandidate(schema.intervenants_principaux, "amo_hqe", amoHqeCandidate);

            if (schema.intervenants_principaux.ContainsKey("bet"))
            {
                schema.intervenants_principaux.Remove("bet");
            }

            foreach (var key in schema.intervenants_principaux.Keys.ToList())
            {
                schema.intervenants_principaux[key] = NormalizeIntervenantFieldValue(key, schema.intervenants_principaux[key]);
            }
        }

        private static DossierSchema BuildSchema(string folder, List<DocumentRecord> documents)
        {
            var schema = new DossierSchema { dossier = Path.GetFileName(folder) };
            var rcDocs = documents.Where(x => x.type_document == "rc").ToList();
            var techDocs = documents.Where(x => x.type_document == "descriptif" || x.type_document == "cctp" || x.type_document == "piece_ecrite_lot").ToList();
            var identityDocs = SelectIdentityDocuments(documents);
            var contractDocs = SelectContractDocuments(documents);
            var detailDocs = techDocs.Any() ? techDocs : documents;

            foreach (var doc in documents)
            {
                schema.documents_sources.Add(new DocumentSource
                {
                    nom = doc.name,
                    chemin = doc.path,
                    type_document = doc.type_document,
                    confiance_type = doc.confiance_type,
                    nb_pages = doc.page_count
                });
                schema.type_document_detecte.Add(doc.name + " => " + doc.type_document + " (" + doc.confiance_type + ")");
                if (doc.confiance_type == "faible")
                {
                    schema.points_de_vigilance.Add("Classification a verifier pour " + doc.name + " : type detecte = " + doc.type_document + ".");
                }
            }

            AddField(schema.informations_generales, "nom_projet", FindProjectNameField(folder, documents), schema.champs_non_trouves, "informations_generales");
            AddField(schema.informations_generales, "objet_consultation", FindConsultationObjectField(contractDocs, documents), schema.champs_non_trouves, "informations_generales");
            AddField(schema.informations_generales, "situation_geographique", FindField(identityDocs, documents, new[] { "situation geographique", "localisation", "lieu des travaux", "lieu d'execution" }, new[] { @"(?im)(?:situation geographique|localisation|lieu des travaux|lieu d'execution)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "informations_generales");
            AddField(schema.informations_generales, "surface_terrain", FindSurfaceTerrainField(identityDocs, documents), schema.champs_non_trouves, "informations_generales");
            AddField(schema.informations_generales, "consistance_projet", FindField(identityDocs, detailDocs, new[] { "consistance du projet", "presentation du projet", "description du projet", "typologie des batiments" }, new[] { @"(?im)(?:consistance du projet|presentation du projet|description du projet|typologie des batiments)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "informations_generales");
            AddField(schema.informations_generales, "superficies_globales_shob", FindField(identityDocs, documents, new[] { "shob", "surface shob", "superficies globales" }, new[] { @"(?im)(?:shob|surface shob|superficie globale|superficies globales)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "informations_generales");

            AddField(schema.intervenants_principaux, "maitrise_ouvrage", FindField(identityDocs, documents, new[] { "maitre d'ouvrage", "maitrise d'ouvrage" }, new[] { @"(?im)(?:maitre d['’]ouvrage|maitrise d['’]ouvrage)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "intervenants_principaux");
            AddField(schema.intervenants_principaux, "maitrise_oeuvre_architectes", FindField(identityDocs, documents, new[] { "maitre d'oeuvre", "maitrise d'oeuvre", "architecte" }, new[] { @"(?im)(?:maitre d['’]oeuvre|maitrise d['’]oeuvre|architecte(?:s)?)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "intervenants_principaux");
            AddField(schema.intervenants_principaux, "bet", FindField(identityDocs, documents, new[] { "bureau d'etudes", "bet", "bet fluides", "bet structure", "bet securite" }, new[] { @"(?im)(?:bureau[x]? d['’]etudes(?: techniques)?|bet(?: fluides| structure| securite)?)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "intervenants_principaux");
            AddField(schema.intervenants_principaux, "bureau_controle", FindField(identityDocs, documents, new[] { "bureau de controle", "controle technique" }, new[] { @"(?im)(?:bureau de controle|controle technique)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "intervenants_principaux");

            AddField(schema.calendrier_validite, "duree_previsionnelle_travaux", FindField(contractDocs, documents, new[] { "duree previsionnelle des travaux", "duree des travaux", "delai d'execution" }, new[] { @"(?im)(?:duree previsionnelle des travaux|duree des travaux|delai d['’]execution)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "calendrier_validite");
            AddField(schema.calendrier_validite, "delai_validite_offres", FindField(contractDocs, documents, new[] { "delai de validite des offres", "validite des offres" }, new[] { @"(?im)(?:delai de validite des offres|validite des offres)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "calendrier_validite");

            AddField(schema.conditions_contractuelles_majeures, "nature_forme_marche", FindField(contractDocs, documents, new[] { "forme du marche", "nature du marche", "allotissement" }, new[] { @"(?im)(?:forme du marche|nature du marche|allotissement)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "conditions_contractuelles_majeures");
            AddField(schema.conditions_contractuelles_majeures, "retenues_garantie_cautions", FindField(contractDocs, documents, new[] { "retenue de garantie", "garantie a premiere demande", "caution", "cautionnement" }, new[] { @"(?im)(?:retenue de garantie|garantie a premiere demande|caution(?:nement)?)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "conditions_contractuelles_majeures");
            AddField(schema.conditions_contractuelles_majeures, "modalites_delais_paiement", FindField(contractDocs, documents, new[] { "modalites de paiement", "delais de paiement", "paiement" }, new[] { @"(?im)(?:modalites de paiement|delais de paiement|paiement)\s*[:\-]?\s*(?<value>[^\r\n]+)" }), schema.champs_non_trouves, "conditions_contractuelles_majeures");

            AddField(schema.intervenants_principaux, "maitrise_ouvrage_deleguee", FindDelegatedMoaField(identityDocs, documents), schema.champs_non_trouves, "intervenants_principaux");
            AddField(schema.intervenants_principaux, "opc", FindOpcField(identityDocs, documents), schema.champs_non_trouves, "intervenants_principaux");
            AddField(schema.intervenants_principaux, "amo_hqe", FindAmoHqeField(identityDocs, documents), schema.champs_non_trouves, "intervenants_principaux");
            AddField(schema.calendrier_validite, "date_limite_remise_offres", FindOfferDeadlineField(contractDocs, documents), schema.champs_non_trouves, "calendrier_validite");
            AddField(schema.conditions_contractuelles_majeures, "assurance_trc", FindAssuranceTrcField(contractDocs, documents), schema.champs_non_trouves, "conditions_contractuelles_majeures");

            AddTopic(schema.dispositions_generales_coordination, "objet_limites_prestations", detailDocs, "objet", "prestations", "limites", "lot fluid", "lot cvc", "lot plomberie");
            AddTopic(schema.dispositions_generales_coordination, "documents_notes_plans_a_fournir", detailDocs, "note de calcul", "plans d'execution", "recollement", "dossier d'execution", "plans", "fournir");
            AddTopic(schema.dispositions_generales_coordination, "coordination_autres_corps_etat", detailDocs, "coordination", "corps d'etat", "gros oeuvre", "electricite", "etancheite");

            AddTopic(schema.plomberie_sanitaire_ecs, "bases_calcul_debits_hypotheses", detailDocs, "base de calcul", "debit", "simultaneite", "hypothese");
            AddTopic(schema.plomberie_sanitaire_ecs, "materiaux_tubes_vannes_accessoires", detailDocs, "tubes", "vannes", "accessoires", "materiaux", "cuivre", "pex", "polypropylene");
            AddTopic(schema.plomberie_sanitaire_ecs, "reseaux_distribution_calorifugeage", detailDocs, "distribution", "calorifuge", "reseaux", "ecs", "eau chaude", "eau froide");
            AddTopic(schema.plomberie_sanitaire_ecs, "systemes_evacuation", detailDocs, "eaux usees", "eaux vannes", "eaux pluviales", "evacuation", " ep ", " eu ", " ev ");
            AddTopic(schema.plomberie_sanitaire_ecs, "appareillage_sanitaire", detailDocs, "appareillage sanitaire", "lavabo", "wc", "robinetterie", "sanitaire");
            AddTopic(schema.plomberie_sanitaire_ecs, "production_ecs", detailDocs, "eau chaude sanitaire", "ecs", "solaire", "appoint", "chauffe-eau", "ballon");

            AddTopic(schema.genie_climatique, "systemes_production_energie", detailDocs, "vrv", "vrf", "climatisation", "pac", "groupe");
            AddTopic(schema.genie_climatique, "unites_exterieures_interieures", detailDocs, "unite exterieure", "unite interieure", "cassette", "split", "gainable");
            AddTopic(schema.genie_climatique, "reseaux_aerauliques", detailDocs, "gaine", "diffuseur", "grille", "aeraulique", "isolation");
            AddTopic(schema.genie_climatique, "regulation_automatismes_gtc", detailDocs, "regulation", "automatisme", "gtc", "gestion technique centralisee", "commande");
            AddTopic(schema.genie_climatique, "vmc_air_neuf", detailDocs, "vmc", "air neuf", "ventilation", "centrale de traitement d'air", "cta");

            AddTopic(schema.protection_incendie_desenfumage, "reseaux_incendie", detailDocs, "ria", "colonne seche", "incendie");
            AddTopic(schema.protection_incendie_desenfumage, "moyens_secours", detailDocs, "extincteur", "signaletique", "moyens de secours");
            AddTopic(schema.protection_incendie_desenfumage, "systemes_desenfumage", detailDocs, "desenfumage", "caisson", "volet", "clapet");
            AddTopic(schema.protection_incendie_desenfumage, "resistance_feu_conduits", detailDocs, "resistance au feu", "coupe-feu", "conduits");

            AddTopic(schema.equipements_pompage_specifiques, "stations_relevage_surpression", detailDocs, "relevage", "surpression", "pompage", "eau potable");
            AddTopic(schema.equipements_pompage_specifiques, "filtration_traitement_bassins", detailDocs, "filtration", "traitement", "bassin", "piscine");

            AddTopic(schema.execution_qualite_environnement, "modes_operatoires_regles_art", detailDocs, "regles de l'art", "mode operatoire", "mise en oeuvre", "execution");
            AddTopic(schema.execution_qualite_environnement, "normes_reglements_conformite", detailDocs, "nf", "dtu", "norme", "reglement", "conformite");
            AddTopic(schema.execution_qualite_environnement, "exigences_confort", detailDocs, "acoustique", "thermique", "confort", "isolation phonique");

            AddTopic(schema.controles_essais_receptions, "epreuves_etancheite_pression", detailDocs, "etancheite", "pression", "epreuve");
            AddTopic(schema.controles_essais_receptions, "essais_performance", detailDocs, "essais", "performance", "frigorifique", "aeraulique", "mise au point");
            AddTopic(schema.controles_essais_receptions, "reception_provisoire_definitive", detailDocs, "reception provisoire", "reception definitive", "reception");
            AddTopic(schema.controles_essais_receptions, "garanties", detailDocs, "garantie", "periode de garantie", "garantie de parfait achevement");

            schema.identite_projet["informations_generales"] = schema.informations_generales;
            schema.identite_projet["intervenants_principaux"] = schema.intervenants_principaux;
            schema.identite_projet["calendrier_validite"] = schema.calendrier_validite;
            schema.identite_projet["conditions_contractuelles_majeures"] = schema.conditions_contractuelles_majeures;
            NormalizeIntervenantsBlock(schema, identityDocs, documents);
            NormalizeGeneralIdentityFields(schema, identityDocs, detailDocs);
            NormalizeCalendarFields(schema, contractDocs, documents);
            NormalizeContractFields(schema);
            BackfillCriticalFields(schema, identityDocs, contractDocs, detailDocs, documents);
            NormalizeGeneralIdentityFields(schema, identityDocs, detailDocs);
            NormalizeContractFields(schema);
            AuditIntervenantAmbiguities(schema, identityDocs, documents);
            AuditGeneralIdentityAmbiguities(schema, identityDocs, detailDocs, documents);
            schema.champs_non_trouves = ComputeMissingFields(schema);
            PruneSchemaAlerts(schema);

            if (!rcDocs.Any()) schema.points_de_vigilance.Add("Aucun RC detecte avec confiance suffisante. Les donnees contractuelles peuvent etre incompletes.");
            if (!techDocs.Any()) schema.points_de_vigilance.Add("Aucun descriptif technique / CCTP detecte avec confiance suffisante. Les donnees techniques peuvent etre incompletes.");
            return schema;
        }

        private static DossierSchema BuildSchemaWithGemini(string folder, List<DocumentRecord> documents, string apiKey)
        {
            var schema = new DossierSchema { dossier = Path.GetFileName(folder) };

            foreach (var doc in documents)
            {
                schema.documents_sources.Add(new DocumentSource
                {
                    nom = doc.name,
                    chemin = doc.path,
                    type_document = doc.type_document,
                    confiance_type = doc.confiance_type,
                    nb_pages = doc.page_count
                });
                schema.type_document_detecte.Add(doc.name + " => " + doc.type_document + " (" + doc.confiance_type + ")");
            }

            schema.informations_generales = EmptyFieldBlock("nom_projet", "objet_consultation", "situation_geographique", "surface_terrain", "consistance_projet", "superficies_globales_shob");
            schema.intervenants_principaux = EmptyFieldBlock("maitrise_ouvrage", "maitrise_ouvrage_deleguee", "maitrise_oeuvre_architectes", "bet", "bet_technique_fluides", "bet_structure", "bet_securite_incendie", "bureau_controle", "opc", "amo_hqe");
            schema.calendrier_validite = EmptyFieldBlock("duree_previsionnelle_travaux", "delai_validite_offres", "date_limite_remise_offres");
            schema.conditions_contractuelles_majeures = EmptyFieldBlock("nature_forme_marche", "retenues_garantie_cautions", "modalites_delais_paiement", "assurance_trc");
            schema.dispositions_generales_coordination = EmptySnippetBlock("objet_limites_prestations", "documents_notes_plans_a_fournir", "coordination_autres_corps_etat");
            schema.plomberie_sanitaire_ecs = EmptySnippetBlock("bases_calcul_debits_hypotheses", "materiaux_tubes_vannes_accessoires", "reseaux_distribution_calorifugeage", "systemes_evacuation", "appareillage_sanitaire", "production_ecs");
            schema.genie_climatique = EmptySnippetBlock("systemes_production_energie", "unites_exterieures_interieures", "reseaux_aerauliques", "regulation_automatismes_gtc", "vmc_air_neuf");
            schema.protection_incendie_desenfumage = EmptySnippetBlock("reseaux_incendie", "moyens_secours", "systemes_desenfumage", "resistance_feu_conduits");
            schema.equipements_pompage_specifiques = EmptySnippetBlock("stations_relevage_surpression", "filtration_traitement_bassins");
            schema.execution_qualite_environnement = EmptySnippetBlock("modes_operatoires_regles_art", "normes_reglements_conformite", "exigences_confort");
            schema.controles_essais_receptions = EmptySnippetBlock("epreuves_etancheite_pression", "essais_performance", "reception_provisoire_definitive", "garanties");

            var pdfDocuments = documents.Where(x => (x.extension ?? string.Empty).Equals(".pdf", StringComparison.OrdinalIgnoreCase)).ToList();
            foreach (var doc in pdfDocuments)
            {
                var responseObject = GenerateGeminiStructuredResponseForDocument(Path.GetFileName(folder), doc, apiKey);
                var partial = ParseGeminiResponseObject(Path.GetFileName(folder), responseObject);
                SanitizeGeminiPartialSchema(partial);
                MergePartialSchema(schema, partial, doc.type_document);
            }

            var detailDocs = documents.Where(x => x.type_document == "descriptif" || x.type_document == "cctp" || x.type_document == "piece_ecrite_lot").ToList();
            var identityDocs = SelectIdentityDocuments(documents);
            var contractDocs = SelectContractDocuments(documents);
            NormalizeIntervenantsBlock(schema, identityDocs, documents);
            NormalizeGeneralIdentityFields(schema, identityDocs, detailDocs.Any() ? detailDocs : documents);
            NormalizeCalendarFields(schema, contractDocs, documents);
            NormalizeContractFields(schema);
            BackfillCriticalFields(schema, identityDocs, contractDocs, detailDocs.Any() ? detailDocs : documents, documents);
            NormalizeGeneralIdentityFields(schema, identityDocs, detailDocs.Any() ? detailDocs : documents);
            NormalizeContractFields(schema);
            AuditIntervenantAmbiguities(schema, identityDocs, documents);
            AuditGeneralIdentityAmbiguities(schema, identityDocs, detailDocs.Any() ? detailDocs : documents, documents);

            FieldValue currentLocation;
            schema.informations_generales.TryGetValue("situation_geographique", out currentLocation);
            if (NeedsPreciseLocationRescue(currentLocation))
            {
                var rescuedLocation = GenerateGeminiPreciseLocationField(Path.GetFileName(folder), documents, apiKey);
                if (rescuedLocation != null && !string.IsNullOrWhiteSpace(rescuedLocation.value))
                {
                    schema.informations_generales["situation_geographique"] = ChooseBetterLocation(currentLocation, rescuedLocation) ?? rescuedLocation;
                }
            }

            schema.champs_non_trouves = ComputeMissingFields(schema);
            PruneSchemaAlerts(schema);

            schema.identite_projet["informations_generales"] = schema.informations_generales;
            schema.identite_projet["intervenants_principaux"] = schema.intervenants_principaux;
            schema.identite_projet["calendrier_validite"] = schema.calendrier_validite;
            schema.identite_projet["conditions_contractuelles_majeures"] = schema.conditions_contractuelles_majeures;

            return schema;
        }

        private static DossierSchema ParseGeminiResponseObject(string dossierName, Dictionary<string, object> responseObject)
        {
            var schema = new DossierSchema { dossier = dossierName };

            schema.informations_generales = ReadFieldBlock(responseObject, "informations_generales", new[]
            {
                "nom_projet", "objet_consultation", "situation_geographique", "surface_terrain", "consistance_projet", "superficies_globales_shob"
            });
            schema.intervenants_principaux = ReadFieldBlock(responseObject, "intervenants_principaux", new[]
            {
                "maitrise_ouvrage", "maitrise_ouvrage_deleguee", "maitrise_oeuvre_architectes", "bet", "bet_technique_fluides", "bet_structure", "bet_securite_incendie", "bureau_controle", "opc", "amo_hqe"
            });
            schema.calendrier_validite = ReadFieldBlock(responseObject, "calendrier_validite", new[]
            {
                "duree_previsionnelle_travaux", "delai_validite_offres", "date_limite_remise_offres"
            });
            schema.conditions_contractuelles_majeures = ReadFieldBlock(responseObject, "conditions_contractuelles_majeures", new[]
            {
                "nature_forme_marche", "retenues_garantie_cautions", "modalites_delais_paiement", "assurance_trc"
            });

            schema.dispositions_generales_coordination = ReadSnippetBlock(responseObject, "dispositions_generales_coordination", new[]
            {
                "objet_limites_prestations", "documents_notes_plans_a_fournir", "coordination_autres_corps_etat"
            });
            schema.plomberie_sanitaire_ecs = ReadSnippetBlock(responseObject, "plomberie_sanitaire_ecs", new[]
            {
                "bases_calcul_debits_hypotheses", "materiaux_tubes_vannes_accessoires", "reseaux_distribution_calorifugeage",
                "systemes_evacuation", "appareillage_sanitaire", "production_ecs"
            });
            schema.genie_climatique = ReadSnippetBlock(responseObject, "genie_climatique", new[]
            {
                "systemes_production_energie", "unites_exterieures_interieures", "reseaux_aerauliques",
                "regulation_automatismes_gtc", "vmc_air_neuf"
            });
            schema.protection_incendie_desenfumage = ReadSnippetBlock(responseObject, "protection_incendie_desenfumage", new[]
            {
                "reseaux_incendie", "moyens_secours", "systemes_desenfumage", "resistance_feu_conduits"
            });
            schema.equipements_pompage_specifiques = ReadSnippetBlock(responseObject, "equipements_pompage_specifiques", new[]
            {
                "stations_relevage_surpression", "filtration_traitement_bassins"
            });
            schema.execution_qualite_environnement = ReadSnippetBlock(responseObject, "execution_qualite_environnement", new[]
            {
                "modes_operatoires_regles_art", "normes_reglements_conformite", "exigences_confort"
            });
            schema.controles_essais_receptions = ReadSnippetBlock(responseObject, "controles_essais_receptions", new[]
            {
                "epreuves_etancheite_pression", "essais_performance", "reception_provisoire_definitive", "garanties"
            });

            schema.points_cles = ReadStringList(responseObject, "points_cles");
            schema.points_de_vigilance = ReadStringList(responseObject, "points_de_vigilance");
            schema.champs_non_trouves = ReadStringList(responseObject, "champs_non_trouves");
            schema.zones_d_ambiguite = ReadStringList(responseObject, "zones_d_ambiguite");
            return schema;
        }

        private static void MergePartialSchema(DossierSchema target, DossierSchema partial, string documentType)
        {
            MergeFieldBlock(target.informations_generales, partial.informations_generales, documentType, "identity", target.zones_d_ambiguite);
            MergeFieldBlock(target.intervenants_principaux, partial.intervenants_principaux, documentType, "identity", target.zones_d_ambiguite);
            MergeFieldBlock(target.calendrier_validite, partial.calendrier_validite, documentType, "rc", target.zones_d_ambiguite);
            MergeFieldBlock(target.conditions_contractuelles_majeures, partial.conditions_contractuelles_majeures, documentType, "rc", target.zones_d_ambiguite);

            MergeSnippetBlock(target.dispositions_generales_coordination, partial.dispositions_generales_coordination, documentType);
            MergeSnippetBlock(target.plomberie_sanitaire_ecs, partial.plomberie_sanitaire_ecs, documentType);
            MergeSnippetBlock(target.genie_climatique, partial.genie_climatique, documentType);
            MergeSnippetBlock(target.protection_incendie_desenfumage, partial.protection_incendie_desenfumage, documentType);
            MergeSnippetBlock(target.equipements_pompage_specifiques, partial.equipements_pompage_specifiques, documentType);
            MergeSnippetBlock(target.execution_qualite_environnement, partial.execution_qualite_environnement, documentType);
            MergeSnippetBlock(target.controles_essais_receptions, partial.controles_essais_receptions, documentType);

            MergeUniqueStrings(target.points_cles, partial.points_cles, 10);
            MergeUniqueStrings(target.points_de_vigilance, partial.points_de_vigilance, 20);
            MergeUniqueStrings(target.zones_d_ambiguite, partial.zones_d_ambiguite, 20);
        }

        private static void MergeFieldBlockAsFallback(Dictionary<string, FieldValue> target, Dictionary<string, FieldValue> partial)
        {
            foreach (var key in partial.Keys)
            {
                var candidate = partial[key];
                if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
                {
                    if (!target.ContainsKey(key))
                    {
                        target[key] = EmptyField();
                    }
                    continue;
                }

                FieldValue current;
                if (!target.TryGetValue(key, out current) || current == null || string.IsNullOrWhiteSpace(current.value))
                {
                    target[key] = candidate;
                    continue;
                }

                if (CanonicalFieldKey(current.value) == CanonicalFieldKey(candidate.value))
                {
                    continue;
                }

                if (IsSuspectCriticalField(key, current)
                    || string.Equals(current.confidence, "faible", StringComparison.OrdinalIgnoreCase)
                    || string.Equals(current.confidence, "non_trouve", StringComparison.OrdinalIgnoreCase))
                {
                    target[key] = candidate;
                }
            }
        }

        private static void MergeGeminiEnrichmentSchema(DossierSchema target, DossierSchema partial, string documentType)
        {
            MergeFieldBlockAsFallback(target.informations_generales, partial.informations_generales);
            MergeFieldBlockAsFallback(target.intervenants_principaux, partial.intervenants_principaux);
            MergeFieldBlockAsFallback(target.calendrier_validite, partial.calendrier_validite);
            MergeFieldBlockAsFallback(target.conditions_contractuelles_majeures, partial.conditions_contractuelles_majeures);

            FieldValue candidateConsistance;
            if (partial.informations_generales.TryGetValue("consistance_projet", out candidateConsistance)
                && candidateConsistance != null
                && !string.IsNullOrWhiteSpace(candidateConsistance.value))
            {
                FieldValue currentConsistance;
                target.informations_generales.TryGetValue("consistance_projet", out currentConsistance);
                var choice = ChooseMoreDetailedConsistance(currentConsistance, candidateConsistance);
                if (choice != null && !ReferenceEquals(choice, currentConsistance))
                {
                    target.informations_generales["consistance_projet"] = choice;
                }
            }

            MergeSnippetBlock(target.dispositions_generales_coordination, partial.dispositions_generales_coordination, documentType);
            MergeSnippetBlock(target.plomberie_sanitaire_ecs, partial.plomberie_sanitaire_ecs, documentType);
            MergeSnippetBlock(target.genie_climatique, partial.genie_climatique, documentType);
            MergeSnippetBlock(target.protection_incendie_desenfumage, partial.protection_incendie_desenfumage, documentType);
            MergeSnippetBlock(target.equipements_pompage_specifiques, partial.equipements_pompage_specifiques, documentType);
            MergeSnippetBlock(target.execution_qualite_environnement, partial.execution_qualite_environnement, documentType);
            MergeSnippetBlock(target.controles_essais_receptions, partial.controles_essais_receptions, documentType);

            MergeUniqueStrings(target.points_cles, partial.points_cles, 10);
            MergeUniqueStrings(target.points_de_vigilance, partial.points_de_vigilance, 20);
            MergeUniqueStrings(target.zones_d_ambiguite, partial.zones_d_ambiguite, 20);
        }

        private static void SanitizeGeminiPartialSchema(DossierSchema partial)
        {
            if (partial == null)
            {
                return;
            }

            foreach (var key in partial.informations_generales.Keys.ToList())
            {
                partial.informations_generales[key] = NormalizeSimpleField(key, partial.informations_generales[key]);
            }

            foreach (var key in partial.intervenants_principaux.Keys.ToList())
            {
                partial.intervenants_principaux[key] = NormalizeIntervenantFieldValue(key, partial.intervenants_principaux[key]);
            }

            foreach (var key in partial.calendrier_validite.Keys.ToList())
            {
                partial.calendrier_validite[key] = NormalizeSimpleField(key, partial.calendrier_validite[key]);
                if (IsSuspectCriticalField(key, partial.calendrier_validite[key]))
                {
                    partial.calendrier_validite[key] = EmptyField();
                }
            }

            foreach (var key in partial.conditions_contractuelles_majeures.Keys.ToList())
            {
                partial.conditions_contractuelles_majeures[key] = NormalizeSimpleField(key, partial.conditions_contractuelles_majeures[key]);
            }

            if (IsSuspectCriticalField("surface_terrain", partial.informations_generales["surface_terrain"]))
            {
                partial.informations_generales["surface_terrain"] = EmptyField();
            }

            if (IsSuspectCriticalField("superficies_globales_shob", partial.informations_generales["superficies_globales_shob"]))
            {
                partial.informations_generales["superficies_globales_shob"] = EmptyField();
            }

            var location = partial.informations_generales["situation_geographique"];
            if (location != null && !string.IsNullOrWhiteSpace(location.value) && !LooksLikeLocationValue(location.value))
            {
                partial.informations_generales["situation_geographique"] = EmptyField();
            }

            var consistance = partial.informations_generales["consistance_projet"];
            if (consistance != null && !string.IsNullOrWhiteSpace(consistance.value) && IsSuspectCriticalField("consistance_projet", consistance))
            {
                partial.informations_generales["consistance_projet"] = EmptyField();
            }
        }

        private static void MergeFieldBlock(Dictionary<string, FieldValue> target, Dictionary<string, FieldValue> partial, string documentType, string priorityMode, List<string> ambiguities)
        {
            foreach (var key in partial.Keys)
            {
                var candidate = partial[key];
                if (candidate == null || string.IsNullOrWhiteSpace(candidate.value))
                {
                    if (!target.ContainsKey(key))
                    {
                        target[key] = EmptyField();
                    }
                    continue;
                }

                FieldValue current;
                target.TryGetValue(key, out current);
                if (current == null || string.IsNullOrWhiteSpace(current.value))
                {
                    target[key] = candidate;
                    continue;
                }

                if (CanonicalFieldKey(current.value) == CanonicalFieldKey(candidate.value))
                {
                    continue;
                }

                var currentPriority = FieldPriorityForDocumentType(DetectTypeFromSource(current.source), priorityMode);
                var candidatePriority = FieldPriorityForDocumentType(documentType, priorityMode);
                if (AreFieldValuesCompatible(current.value, candidate.value))
                {
                    if (candidatePriority > currentPriority || (candidatePriority == currentPriority && candidate.value.Length > current.value.Length))
                    {
                        target[key] = candidate;
                    }
                    continue;
                }

                if (candidatePriority > currentPriority)
                {
                    var message = BuildSourceAwareAmbiguityMessage(key, current, candidate);
                    if (!string.IsNullOrWhiteSpace(message))
                    {
                        ambiguities.Add(message);
                    }
                    target[key] = candidate;
                }
                else if (candidatePriority == currentPriority)
                {
                    var message = BuildSourceAwareAmbiguityMessage(key, current, candidate);
                    if (!string.IsNullOrWhiteSpace(message))
                    {
                        ambiguities.Add(message);
                    }
                }
            }
        }

        private static void MergeSnippetBlock(Dictionary<string, List<Snippet>> target, Dictionary<string, List<Snippet>> partial, string documentType)
        {
            var keep = IsTechnicalDocumentType(documentType);
            foreach (var key in partial.Keys)
            {
                if (!target.ContainsKey(key))
                {
                    target[key] = new List<Snippet>();
                }

                if (!keep && target[key].Count > 0)
                {
                    continue;
                }

                foreach (var snippet in partial[key].Where(x => x != null && !string.IsNullOrWhiteSpace(x.text)))
                {
                    if (!target[key].Any(x => Normalize(x.text) == Normalize(snippet.text)))
                    {
                        target[key].Add(snippet);
                    }
                }
            }
        }

        private static void MergeUniqueStrings(List<string> target, List<string> partial, int maxCount)
        {
            foreach (var item in partial.Where(x => !string.IsNullOrWhiteSpace(x)))
            {
                if (!target.Any(x => Normalize(x) == Normalize(item)))
                {
                    target.Add(item);
                }
                if (target.Count >= maxCount)
                {
                    return;
                }
            }
        }

        private static bool IsIdentitySupportingDocumentType(string documentType)
        {
            return string.Equals(documentType, "rc", StringComparison.OrdinalIgnoreCase)
                || IsTechnicalDocumentType(documentType)
                || string.Equals(documentType, "dce", StringComparison.OrdinalIgnoreCase)
                || string.Equals(documentType, "devis_descriptif", StringComparison.OrdinalIgnoreCase);
        }

        private static List<DocumentRecord> SelectIdentityDocuments(IEnumerable<DocumentRecord> documents)
        {
            var selected = documents.Where(x => IsIdentitySupportingDocumentType(x.type_document)).ToList();
            return selected.Any() ? selected : documents.ToList();
        }

        private static List<DocumentRecord> SelectContractDocuments(IEnumerable<DocumentRecord> documents)
        {
            var selected = documents.Where(x => string.Equals(x.type_document, "rc", StringComparison.OrdinalIgnoreCase)).ToList();
            return selected.Any() ? selected : documents.ToList();
        }

        private static int FieldPriorityForDocumentType(string documentType, string priorityMode)
        {
            if (string.Equals(priorityMode, "identity", StringComparison.OrdinalIgnoreCase))
            {
                if (string.Equals(documentType, "rc", StringComparison.OrdinalIgnoreCase)) return 3;
                if (IsTechnicalDocumentType(documentType)) return 3;
                if (string.Equals(documentType, "dce", StringComparison.OrdinalIgnoreCase)) return 2;
                if (string.Equals(documentType, "devis_descriptif", StringComparison.OrdinalIgnoreCase)) return 2;
                return 1;
            }

            if (string.Equals(priorityMode, "rc", StringComparison.OrdinalIgnoreCase))
            {
                if (string.Equals(documentType, "rc", StringComparison.OrdinalIgnoreCase)) return 3;
                if (IsTechnicalDocumentType(documentType)) return 2;
                return 1;
            }

            if (IsTechnicalDocumentType(documentType)) return 3;
            if (string.Equals(documentType, "rc", StringComparison.OrdinalIgnoreCase)) return 2;
            return 1;
        }

        private static bool IsTechnicalDocumentType(string documentType)
        {
            return string.Equals(documentType, "descriptif", StringComparison.OrdinalIgnoreCase)
                || string.Equals(documentType, "cctp", StringComparison.OrdinalIgnoreCase)
                || string.Equals(documentType, "piece_ecrite_lot", StringComparison.OrdinalIgnoreCase);
        }

        private static string DetectTypeFromSource(string source)
        {
            if (string.IsNullOrWhiteSpace(source))
            {
                return "autre";
            }
            var normalized = Normalize(source);
            if (normalized.Contains("rc")) return "rc";
            if (normalized.Contains("descriptif")) return "descriptif";
            if (normalized.Contains("cctp")) return "cctp";
            if (normalized.Contains("piece")) return "piece_ecrite_lot";
            return "autre";
        }

        private static string DescribeDocumentTypeForDisplay(string source)
        {
            switch (DetectTypeFromSource(source))
            {
                case "rc":
                    return "RC";
                case "descriptif":
                    return "descriptif";
                case "cctp":
                    return "CCTP";
                case "piece_ecrite_lot":
                    return "descriptif";
                case "dce":
                    return "DCE";
                case "devis_descriptif":
                    return "devis descriptif";
                default:
                    return string.IsNullOrWhiteSpace(source) ? "source non precisee" : CleanWhitespace(Path.GetFileNameWithoutExtension(source));
            }
        }

        private static List<string> ComputeMissingFields(DossierSchema schema)
        {
            var missing = new List<string>();
            AddMissingFieldPaths(missing, "informations_generales", schema.informations_generales);
            AddMissingFieldPaths(missing, "intervenants_principaux", schema.intervenants_principaux);
            AddMissingFieldPaths(missing, "calendrier_validite", schema.calendrier_validite);
            AddMissingFieldPaths(missing, "conditions_contractuelles_majeures", schema.conditions_contractuelles_majeures);
            return missing;
        }

        private static void AddMissingFieldPaths(List<string> target, string prefix, Dictionary<string, FieldValue> fields)
        {
            foreach (var key in fields.Keys)
            {
                if (fields[key] == null || string.IsNullOrWhiteSpace(fields[key].value))
                {
                    target.Add(prefix + "." + key);
                }
            }
        }

        private static Dictionary<string, FieldValue> EmptyFieldBlock(params string[] keys)
        {
            return keys.ToDictionary(x => x, x => EmptyField());
        }

        private static Dictionary<string, List<Snippet>> EmptySnippetBlock(params string[] keys)
        {
            return keys.ToDictionary(x => x, x => new List<Snippet>());
        }

        private static Dictionary<string, FieldValue> ReadFieldBlock(Dictionary<string, object> root, string blockName, string[] keys)
        {
            var result = new Dictionary<string, FieldValue>();
            var block = GetDictionary(root, blockName);
            foreach (var key in keys)
            {
                var entry = GetDictionary(block, key);
                result[key] = new FieldValue
                {
                    value = GetString(entry, "value"),
                    source = GetString(entry, "source"),
                    evidence = GetString(entry, "evidence"),
                    confidence = string.IsNullOrWhiteSpace(GetString(entry, "confidence")) ? "non_trouve" : GetString(entry, "confidence")
                };
            }
            return result;
        }

        private static Dictionary<string, List<Snippet>> ReadSnippetBlock(Dictionary<string, object> root, string blockName, string[] keys)
        {
            var result = new Dictionary<string, List<Snippet>>();
            var block = GetDictionary(root, blockName);
            foreach (var key in keys)
            {
                var items = GetObjectList(block, key)
                    .Select(item => GetDictionary(item))
                    .Where(item => item != null)
                    .Select(item => new Snippet
                    {
                        text = GetString(item, "text"),
                        source = GetString(item, "source")
                    })
                    .Where(x => !string.IsNullOrWhiteSpace(x.text))
                    .ToList();
                result[key] = items;
            }
            return result;
        }

        private static List<string> ReadStringList(Dictionary<string, object> root, string key)
        {
            return GetObjectList(root, key)
                .Select(x =>
                {
                    if (x == null)
                    {
                        return string.Empty;
                    }

                    if (x is string)
                    {
                        return x.ToString();
                    }

                    var dict = x as Dictionary<string, object>;
                    if (dict != null)
                    {
                        if (dict.ContainsKey("text") && dict["text"] != null)
                        {
                            return dict["text"].ToString();
                        }

                        if (dict.ContainsKey("value") && dict["value"] != null)
                        {
                            return dict["value"].ToString();
                        }

                        return string.Empty;
                    }

                    return string.Empty;
                })
                .Select(CleanWhitespace)
                .Where(x => !x.StartsWith("System.Collections.Generic.Dictionary", StringComparison.Ordinal))
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .ToList();
        }

        private static FieldValue ReadSingleField(Dictionary<string, object> root, string key)
        {
            var entry = GetDictionary(root, key);
            return new FieldValue
            {
                value = GetString(entry, "value"),
                source = GetString(entry, "source"),
                evidence = GetString(entry, "evidence"),
                confidence = string.IsNullOrWhiteSpace(GetString(entry, "confidence")) ? "non_trouve" : GetString(entry, "confidence")
            };
        }

        private static Dictionary<string, object> GetDictionary(Dictionary<string, object> root, string key)
        {
            if (root == null || !root.ContainsKey(key) || root[key] == null)
            {
                return new Dictionary<string, object>();
            }
            return GetDictionary(root[key]);
        }

        private static Dictionary<string, object> GetDictionary(object value)
        {
            return value as Dictionary<string, object> ?? new Dictionary<string, object>();
        }

        private static List<object> GetObjectList(Dictionary<string, object> root, string key)
        {
            if (root == null || !root.ContainsKey(key) || root[key] == null)
            {
                return new List<object>();
            }

            var array = root[key] as object[];
            if (array != null)
            {
                return array.ToList();
            }

            var enumerable = root[key] as System.Collections.IEnumerable;
            if (enumerable != null && !(root[key] is string))
            {
                return enumerable.Cast<object>().ToList();
            }

            return new List<object>();
        }

        private static string GetString(Dictionary<string, object> root, string key)
        {
            if (root == null || !root.ContainsKey(key) || root[key] == null)
            {
                return null;
            }
            return root[key].ToString();
        }

        private static string BuildGeminiDocumentExtract(DocumentRecord document)
        {
            var lines = (document.clean_lines ?? new List<string>())
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .ToList();

            if (!lines.Any() && !string.IsNullOrWhiteSpace(document.full_text))
            {
                lines = Regex.Split(document.full_text, @"\r?\n")
                    .Select(CleanWhitespace)
                    .Where(x => !string.IsNullOrWhiteSpace(x))
                    .ToList();
            }

            if (!lines.Any())
            {
                return string.Empty;
            }

            const int maxChars = 90000;
            var builder = new StringBuilder();
            foreach (var line in lines)
            {
                if (builder.Length + line.Length + 1 > maxChars)
                {
                    break;
                }

                builder.AppendLine(line);
            }

            return builder.ToString().Trim();
        }

        private static bool ShouldAttachPdfForVision(DocumentRecord document, string extractedText)
        {
            if (!string.Equals(document.extension ?? string.Empty, ".pdf", StringComparison.OrdinalIgnoreCase))
            {
                return false;
            }

            if (string.IsNullOrWhiteSpace(document.path) || !File.Exists(document.path))
            {
                return false;
            }

            var fileInfo = new FileInfo(document.path);
            if (fileInfo.Length > 8 * 1024 * 1024)
            {
                return false;
            }

            if (document.page_count > 40)
            {
                return false;
            }

            var frontLines = (document.clean_lines ?? new List<string>())
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .Take(40)
                .ToList();

            if (!frontLines.Any())
            {
                return true;
            }

            if (LooksLikeNoisyPdfExtraction(extractedText) || LooksLikeNoisyPdfExtraction(string.Join("\n", frontLines)))
            {
                return true;
            }

            var frontText = Normalize(string.Join(" ", frontLines));
            var anchorCount = 0;
            foreach (var anchor in new[]
            {
                "maitre d'ouvrage", "maitrise d'ouvrage", "architecte", "maitre d'oeuvre", "bet", "bureau de controle",
                "localisation", "situation geographique", "objet", "lot", "titre", "adresse"
            })
            {
                if (frontText.Contains(Normalize(anchor)))
                {
                    anchorCount++;
                }
            }

            return string.IsNullOrWhiteSpace(extractedText)
                || extractedText.Length < 1800
                || anchorCount < 1;
        }

        private static string PrepareGeminiExtractForVision(string extractedText)
        {
            if (string.IsNullOrWhiteSpace(extractedText))
            {
                return string.Empty;
            }

            var lines = Regex.Split(extractedText, @"\r?\n")
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .Take(180)
                .ToList();

            var front = string.Join("\n", lines).Trim();
            return front.Length > 16000 ? front.Substring(0, 16000) : front;
        }

        private static bool LooksLikeNoisyPdfExtraction(string text)
        {
            if (string.IsNullOrWhiteSpace(text))
            {
                return true;
            }

            var sample = text.Length > 5000 ? text.Substring(0, 5000) : text;
            var score = 0;
            score += Regex.Matches(sample, @"\b[A-Z]{2,}m[A-Z]{2,}\b").Count;
            score += Regex.Matches(sample, @"\b\d[A-Za-z]{3,}\b").Count;
            score += Regex.Matches(sample, @"[ÃÂ�¶µ]").Count;
            score += Regex.Matches(sample, @"\b(?:WUR|FRQ|GHV|SXL|SRX|TXL|6XU|3RX|0RO|/D)\w{3,}\b", RegexOptions.IgnoreCase).Count;
            return score >= 3;
        }

        private static bool NeedsPreciseLocationRescue(FieldValue field)
        {
            if (field == null || string.IsNullOrWhiteSpace(field.value))
            {
                return true;
            }

            var normalized = Normalize(field.value);
            var tokens = normalized.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries).Length;
            return LooksLikeOfficeAddressLocation(field.value)
                || LooksLikeAdministrativeRegion(field.value)
                || (!LooksLikeSitePreciseLocation(field.value) && tokens <= 3);
        }

        private static FieldValue GenerateGeminiPreciseLocationField(string projectName, IEnumerable<DocumentRecord> documents, string apiKey)
        {
            var serializer = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
            var selectedDocs = (documents ?? Enumerable.Empty<DocumentRecord>())
                .Where(x => string.Equals(x.extension ?? string.Empty, ".pdf", StringComparison.OrdinalIgnoreCase))
                .OrderByDescending(x => string.Equals(x.type_document, "rc", StringComparison.OrdinalIgnoreCase))
                .ThenByDescending(x => IsTechnicalDocumentType(x.type_document))
                .Take(2)
                .ToList();

            if (!selectedDocs.Any())
            {
                return EmptyField();
            }

            var parts = new List<object>
            {
                new Dictionary<string, object>
                {
                    { "text",
                        "Tu verifies UNIQUEMENT la localisation exacte du site du projet de construction.\n" +
                        "Interdictions absolues :\n" +
                        "- ne jamais retourner l'adresse de depot des offres\n" +
                        "- ne jamais retourner l'adresse d'un siege social, business tower, bureau, etage, appartement, bureau d'etudes ou bureau de controle\n" +
                        "- ne jamais preferer une adresse administrative ou de bureau a un site de type quartier, rond-point, boulevard, avenue ou zone de projet\n" +
                        "- si seule la ville est certaine, retourne seulement la ville\n\n" +
                        "Retourne uniquement un JSON valide sous la forme :\n" +
                        "{\"situation_geographique\":{\"value\":\"\",\"source\":\"\",\"evidence\":\"\",\"confidence\":\"\"}}\n\n" +
                        "Projet : " + projectName }
                }
            };

            foreach (var doc in selectedDocs)
            {
                var extractedText = PrepareGeminiExtractForVision(BuildGeminiDocumentExtract(doc));
                parts.Add(new Dictionary<string, object>
                {
                    { "text", "Document pertinent : " + doc.name + " | type local=" + doc.type_document }
                });

                if (!string.IsNullOrWhiteSpace(extractedText))
                {
                    parts.Add(new Dictionary<string, object>
                    {
                        { "text", "Extrait de tete du document :\n" + extractedText }
                    });
                }

                if (ShouldAttachPdfForVision(doc, extractedText))
                {
                    parts.Add(new Dictionary<string, object>
                    {
                        { "inline_data", new Dictionary<string, object>
                            {
                                { "mime_type", "application/pdf" },
                                { "data", Convert.ToBase64String(File.ReadAllBytes(doc.path)) }
                            }
                        }
                    });
                }
            }

            var payload = new Dictionary<string, object>
            {
                { "contents", new object[]
                    {
                        new Dictionary<string, object>
                        {
                            { "role", "user" },
                            { "parts", parts.ToArray() }
                        }
                    }
                },
                { "generationConfig", new Dictionary<string, object>
                    {
                        { "responseMimeType", "application/json" }
                    }
                }
            };

            var response = PostJson("https://generativelanguage.googleapis.com/v1beta/models/" + Options.GeminiDefaultModel + ":generateContent?key=" + Uri.EscapeDataString(apiKey), serializer.Serialize(payload), "application/json");
            Dictionary<string, object> parsed;
            try
            {
                parsed = serializer.DeserializeObject(response) as Dictionary<string, object>;
            }
            catch (Exception)
            {
                return EmptyField();
            }

            if (parsed == null)
            {
                return EmptyField();
            }

            if (!parsed.ContainsKey("situation_geographique"))
            {
                var candidates = GetObjectList(parsed, "candidates");
                if (!candidates.Any())
                {
                    return EmptyField();
                }

                var firstCandidate = GetDictionary(candidates[0]);
                var content = GetDictionary(firstCandidate, "content");
                var responseParts = GetObjectList(content, "parts");
                if (!responseParts.Any())
                {
                    return EmptyField();
                }

                var textResponse = string.Join("\n", responseParts.Select(part => GetString(GetDictionary(part), "text")).Where(x => !string.IsNullOrWhiteSpace(x)));
                if (string.IsNullOrWhiteSpace(textResponse))
                {
                    return EmptyField();
                }

                try
                {
                    parsed = serializer.DeserializeObject(ExtractJsonPayload(textResponse)) as Dictionary<string, object>;
                }
                catch (Exception)
                {
                    return EmptyField();
                }
            }

            var field = ReadSingleField(parsed, "situation_geographique");
            field = NormalizeSimpleField("situation_geographique", field);
            if (field == null || string.IsNullOrWhiteSpace(field.value) || !LooksLikeLocationValue(field.value) || LooksLikeOfficeAddressLocation(field.value))
            {
                return EmptyField();
            }

            return field;
        }

        private static Dictionary<string, object> GenerateGeminiStructuredResponseForDocument(string projectName, DocumentRecord document, string apiKey)
        {
            var serializer = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
            var parts = new List<object>
            {
                new Dictionary<string, object>
                {
                    { "text", BuildGeminiPromptForDocument(projectName, document) }
                }
            };

            var ext = document.extension ?? string.Empty;
            if (ext == ".pdf")
            {
                var extractedText = BuildGeminiDocumentExtract(document);
                var attachPdfForVision = ShouldAttachPdfForVision(document, extractedText);
                if (attachPdfForVision && LooksLikeNoisyPdfExtraction(extractedText))
                {
                    extractedText = PrepareGeminiExtractForVision(extractedText);
                }
                parts.Add(new Dictionary<string, object>
                {
                    { "text", "Document du dossier : " + document.name + " | type local=" + document.type_document + " | confiance=" + document.confiance_type }
                });
                if (!string.IsNullOrWhiteSpace(extractedText))
                {
                    parts.Add(new Dictionary<string, object>
                    {
                        { "text", "Texte extrait localement du PDF. Utilise ce contenu comme source principale. Il peut contenir de legeres imperfections d'extraction, mais il represente la piece analysee :\n\n" + extractedText }
                    });
                }

                if (attachPdfForVision)
                {
                    parts.Add(new Dictionary<string, object>
                    {
                        { "text", "Le PDF natif est joint pour verification visuelle. Si le texte extrait localement semble bruite, priorise la lecture visuelle du PDF pour les champs critiques : nom du projet, localisation, niveaux, SHOB, surface terrain, duree et validite. Si une valeur numerique n'est pas lisible avec certitude, laisse le champ vide." }
                    });
                    parts.Add(new Dictionary<string, object>
                    {
                        { "inline_data", new Dictionary<string, object>
                            {
                                { "mime_type", "application/pdf" },
                                { "data", Convert.ToBase64String(File.ReadAllBytes(document.path)) }
                            }
                        }
                    });
                }
            }
            else if (ext == ".csv" && !string.IsNullOrWhiteSpace(document.full_text))
            {
                var csvSnippet = document.full_text.Length > 12000 ? document.full_text.Substring(0, 12000) : document.full_text;
                parts.Add(new Dictionary<string, object>
                {
                    { "text", "Contenu CSV du dossier (" + document.name + ") :\n" + csvSnippet }
                });
            }

            var payload = new Dictionary<string, object>
            {
                { "contents", new object[]
                    {
                        new Dictionary<string, object>
                        {
                            { "role", "user" },
                            { "parts", parts.ToArray() }
                        }
                    }
                },
                { "generationConfig", new Dictionary<string, object>
                    {
                        { "responseMimeType", "application/json" }
                    }
                }
            };

            var response = PostJson("https://generativelanguage.googleapis.com/v1beta/models/" + Options.GeminiDefaultModel + ":generateContent?key=" + Uri.EscapeDataString(apiKey), serializer.Serialize(payload), "application/json");
            Dictionary<string, object> parsed;
            try
            {
                parsed = serializer.DeserializeObject(response) as Dictionary<string, object>;
            }
            catch (Exception)
            {
                var preview = string.IsNullOrWhiteSpace(response) ? "<empty>" : (response.Length > 1200 ? response.Substring(0, 1200) : response);
                throw new InvalidOperationException("Reponse Gemini non JSON exploitable: " + preview);
            }
            if (parsed != null && parsed.ContainsKey("informations_generales"))
            {
                return parsed;
            }
            var candidates = GetObjectList(parsed, "candidates");
            if (!candidates.Any())
            {
                var preview = response.Length > 1200 ? response.Substring(0, 1200) : response;
                throw new InvalidOperationException("Gemini n'a retourne aucun candidat. Reponse brute: " + preview);
            }

            var firstCandidate = GetDictionary(candidates[0]);
            var content = GetDictionary(firstCandidate, "content");
            var responseParts = GetObjectList(content, "parts");
            if (!responseParts.Any())
            {
                throw new InvalidOperationException("Gemini n'a retourne aucune partie de contenu.");
            }

            var text = GetString(GetDictionary(responseParts[0]), "text");
            if (string.IsNullOrWhiteSpace(text))
            {
                throw new InvalidOperationException("Gemini n'a retourne aucun JSON exploitable.");
            }

            var jsonText = ExtractJsonPayload(text);
            try
            {
                return serializer.DeserializeObject(jsonText) as Dictionary<string, object>;
            }
            catch (Exception ex)
            {
                var repairedJsonText = RepairJsonStringLiterals(jsonText);
                try
                {
                    return serializer.DeserializeObject(repairedJsonText) as Dictionary<string, object>;
                }
                catch (Exception repairedEx)
                {
                    var preview = jsonText.Length > 1200 ? jsonText.Substring(0, 1200) : jsonText;
                    var repairedPreview = repairedJsonText.Length > 1200 ? repairedJsonText.Substring(0, 1200) : repairedJsonText;
                    throw new InvalidOperationException("JSON Gemini invalide: " + ex.Message + " | Reparation JSON echouee: " + repairedEx.Message + " | Apercu brut: " + preview + " | Apercu repare: " + repairedPreview);
                }
            }
        }

        private static string ExtractJsonPayload(string value)
        {
            var text = (value ?? string.Empty).Trim();
            if (text.StartsWith("```", StringComparison.Ordinal))
            {
                text = Regex.Replace(text, @"^```(?:json)?\s*", string.Empty, RegexOptions.IgnoreCase);
                text = Regex.Replace(text, @"\s*```$", string.Empty);
            }

            var start = text.IndexOf('{');
            var end = text.LastIndexOf('}');
            if (start >= 0 && end > start)
            {
                text = text.Substring(start, end - start + 1);
            }

            return text.Trim();
        }

        private static string RepairJsonStringLiterals(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return value;
            }

            var builder = new StringBuilder(value.Length + 64);
            var inString = false;
            var escaped = false;
            var stringIsKey = false;
            var containerStack = new Stack<char>();
            var objectExpectingKeyStack = new Stack<bool>();

            for (var i = 0; i < value.Length; i++)
            {
                var ch = value[i];

                if (!inString)
                {
                    if (ch == '{')
                    {
                        containerStack.Push(ch);
                        objectExpectingKeyStack.Push(true);
                    }
                    else if (ch == '[')
                    {
                        containerStack.Push(ch);
                    }
                    else if (ch == '}')
                    {
                        if (containerStack.Any())
                        {
                            var container = containerStack.Pop();
                            if (container == '{' && objectExpectingKeyStack.Any())
                            {
                                objectExpectingKeyStack.Pop();
                            }
                        }
                    }
                    else if (ch == ']')
                    {
                        if (containerStack.Any() && containerStack.Peek() == '[')
                        {
                            containerStack.Pop();
                        }
                    }
                    else if (ch == ':')
                    {
                        if (containerStack.Any() && containerStack.Peek() == '{' && objectExpectingKeyStack.Any())
                        {
                            objectExpectingKeyStack.Pop();
                            objectExpectingKeyStack.Push(false);
                        }
                    }
                    else if (ch == ',')
                    {
                        if (containerStack.Any() && containerStack.Peek() == '{' && objectExpectingKeyStack.Any())
                        {
                            objectExpectingKeyStack.Pop();
                            objectExpectingKeyStack.Push(true);
                        }
                    }

                    builder.Append(ch);
                    if (ch == '"')
                    {
                        inString = true;
                        escaped = false;
                        stringIsKey = containerStack.Any()
                            && containerStack.Peek() == '{'
                            && objectExpectingKeyStack.Any()
                            && objectExpectingKeyStack.Peek();
                    }
                    continue;
                }

                if (escaped)
                {
                    builder.Append(ch);
                    escaped = false;
                    continue;
                }

                if (ch == '\\')
                {
                    var next = i + 1 < value.Length ? value[i + 1] : '\0';
                    var nextIsValidEscape =
                        next == '"' ||
                        next == '\\' ||
                        next == '/' ||
                        next == 'b' ||
                        next == 'f' ||
                        next == 'n' ||
                        next == 'r' ||
                        next == 't' ||
                        next == 'u';

                    if (nextIsValidEscape)
                    {
                        builder.Append(ch);
                        escaped = true;
                    }
                    else
                    {
                        builder.Append("\\\\");
                    }
                    continue;
                }

                if (ch == '"')
                {
                    var next = '\0';
                    for (var j = i + 1; j < value.Length; j++)
                    {
                        if (!char.IsWhiteSpace(value[j]))
                        {
                            next = value[j];
                            break;
                        }
                    }

                    var closesString = stringIsKey
                        ? next == ':'
                        : next == ',' || next == '}' || next == ']' || next == '\0';

                    if (closesString)
                    {
                        builder.Append(ch);
                        inString = false;
                        stringIsKey = false;
                    }
                    else
                    {
                        builder.Append("\\\"");
                    }
                    continue;
                }

                if (ch == '\r' || ch == '\n' || ch == '\t')
                {
                    builder.Append(' ');
                    continue;
                }

                if (ch < 32)
                {
                    builder.Append(' ');
                    continue;
                }

                builder.Append(ch);
            }

            return builder.ToString();
        }

        private static string BuildGeminiPromptForDocument(string projectName, DocumentRecord document)
        {
            var lines = new List<string>
            {
                "Tu analyses UNE PIECE d'un dossier projet construction.",
                "Tu dois extraire ce que cette piece apporte reellement, sans inventer.",
                "Le croisement inter-documents sera fait ensuite : n'invente donc pas d'informations absentes de cette piece.",
                "",
                "OBJECTIF :",
                "- identifier au mieux les informations metier presentes dans cette piece",
                "- renseigner le schema complet, mais laisser vide tout ce qui n'est pas present ou pas suffisamment certain",
                "",
                "PRIORISATION DES CHAMPS :",
                "- CRITIQUE : nom du projet, maitrise d'ouvrage, maitrise d'oeuvre / architecte, BET technique / fluides, BET structure, BET securite incendie, objet et consistance du projet, duree travaux / delai d'execution, delai de validite des offres, localisation",
                "- IMPORTANT : surface du terrain, superficie globale SHOB/SHON, modalites de paiement, retenue de garantie, caution, solutions techniques par sous-lot",
                "- BONUS : marques de reference, details techniques fins utiles",
                "",
                "DETECTION INTELLIGENTE : tu reconnais des concepts, pas seulement des mots exacts.",
                "Exemples :",
                "- maitre d'ouvrage peut apparaitre comme MOA, client, promoteur, projet lance par",
                "- duree travaux peut apparaitre comme delai contractuel, duree des travaux, calendrier d'execution, duree previsionnelle",
                "- consistance peut apparaitre comme nature des travaux, description de l'ouvrage, composition du projet",
                "- systemes techniques peut apparaitre comme descriptif des installations, nature des prestations, solutions retenues",
                "",
                "SOURCE DES INFORMATIONS :",
                "- pour l'identite du projet, croise RC et descriptif : le descriptif apporte souvent l'identite technique et administrative, le RC apporte souvent le contexte operationnel, la localisation de site, la SHOB et les intervenants complementaires",
                "- RC prioritaire pour l'objet de la consultation, le calendrier, la validite des offres, les garanties et les conditions contractuelles",
                "- page de garde du descriptif prioritaire pour nom du projet, lot, BET, architecte, version, date",
                "- descriptif technique / CPT / DCE prioritaire pour plomberie, climatisation, incendie, piscine, systemes techniques, normes, essais, execution",
                "- le sommaire sert a comprendre la structure du dossier",
                "",
                "REGLES ANTI-ERREURS :",
                "- ne jamais confondre maitre d'ouvrage, maitrise d'oeuvre deleguee, OPC",
                "- ne jamais confondre surface terrain et surface construite SHOB",
                "- ne jamais confondre date limite de remise des offres avec delai de validite des offres",
                "- pour la localisation, privilegie la ville et le site precis du projet plutot qu'une region administrative trop large",
                "- pour la localisation, n'utilise jamais l'adresse d'un fabricant, d'un representant, d'un bureau d'etudes, d'un bureau de controle ou d'un contact maintenance comme localisation du projet",
                "- pour les intervenants, n'utilise jamais une adresse seule comme nom d'entite ; si seul un cartouche d'adresse est lisible, laisse le champ vide",
                "- pour la consistance, privilegie la description la plus precise du nombre d'immeubles, niveaux, attiques, sous-sols et typologies",
                "- pour le nom du projet, n'utilise jamais un titre generique comme 'PROJET DE CONSTRUCTION', 'DESCRIPTION DES OUVRAGES' ou un enjeu technique comme nom propre du dossier",
                "- si une phrase decrit le projet global et une autre decrit seulement le perimetre de la consultation, ne traite pas cela comme une contradiction : garde le perimetre du contrat dans l'objet et l'operation globale dans la consistance",
                "- ignorer les repetitions de pied de page et de mise en page",
                "- ne pas utiliser les tableaux de prix pour deduire des elements techniques ; le BOQ peut seulement confirmer un sous-lot ou un equipement deja present ailleurs",
                "- si une information est absente, laisse la valeur vide et ajoute le chemin du champ dans champs_non_trouves",
                "- si cette piece contient une ambiguite interne, ajoute une phrase claire dans zones_d_ambiguite",
                "- si une attribution de role est incertaine, ne force pas ; laisse vide et signale en points_de_vigilance",
                "- si un champ d'identite est confirme explicitement par le RC ou par la page de garde du descriptif, sois affirmatif et n'ecris pas 'non specifie' ou 'non precise' pour ce champ",
                "- si RC et descriptif se completent sans se contredire, combine leur precision au lieu de les opposer",
                "- si un acteur apparait comme OPC, AMO HQE, maitrise d'ouvrage deleguee ou developpeur, extrais-le dans le bon champ et ne le confonds jamais avec le BET fluides ni avec la MOA",
                "",
                "GARDE-FOUS DOCUMENTAIRES :",
                "- n'utilise jamais des exemples memorises ou des cas precedents pour completer un dossier courant",
                "- n'invente jamais une duree, une marque, un intervenant ou une localisation si la piece ne le confirme pas",
                "- ne deduis jamais la validite des offres a partir d'une date limite de remise des offres",
                "- ignore les libelles seuls comme 'MAITRE D'OUVRAGE', 'BET', 'ARCHITECTE' ou 'BUREAU DE CONTROLE' si aucun nom d'entite ne suit",
                "- si le texte extrait semble incomplet et que le PDF natif est joint, inspecte visuellement la page de garde et les cartouches pour lire les intervenants presents en image",
                "",
                "STYLE D'EXTRACTION :",
                "- utilite metier maximale, pas de resume vague",
                "- reformulation propre et concise",
                "- ne pas melanger RC et descriptif dans les justifications de source",
                "- pour chaque champ extrait, privilegie la source la plus fiable selon les regles ci-dessus",
                "- pour la synthese detaillee, privilegie les exigences d'execution, les materiaux, les performances, les marques, les normes, les essais et les contraintes de coordination",
                "- privilegie les informations dimensionnantes : debits, pressions, diametres, puissances, classes feu, niveaux acoustiques, epaisseurs d'isolant, type de systeme, type de pose",
                "- si plusieurs phrases existent, conserve d'abord la phrase la plus technique et la plus specifique, pas la plus generale",
                "- evite de remplir les blocs techniques avec des phrases administratives, de consultation, de planning ou de simple rappel contractuel",
                "- n'utilise pas les lignes de sommaire, les intitulés de chapitre seuls ou les phrases de pure introduction comme contenu technique principal",
                "- quand une marque est citee avec 'ou equivalent' ou 'ou similaire', conserve la marque citee et la specification associée sans sur-interpreter",
                "- quand un lot regroupe plusieurs familles techniques, conserve cette realite mais separe autant que possible plomberie, ECS, CVC, incendie, desenfumage, pompage et piscine",
                "- si une information technique est seulement implicite ou trop generique, laisse le champ technique vide plutot que d'inventer une phrase molle",
                "",
                "CONTRAT JSON STRICT A RESPECTER :",
                "- blocs obligatoires : informations_generales, intervenants_principaux, calendrier_validite, conditions_contractuelles_majeures, dispositions_generales_coordination, plomberie_sanitaire_ecs, genie_climatique, protection_incendie_desenfumage, equipements_pompage_specifiques, execution_qualite_environnement, controles_essais_receptions, points_cles, points_de_vigilance, champs_non_trouves, zones_d_ambiguite",
                "- dans informations_generales : nom_projet, objet_consultation, situation_geographique, surface_terrain, consistance_projet, superficies_globales_shob",
                "- dans intervenants_principaux : maitrise_ouvrage, maitrise_ouvrage_deleguee, maitrise_oeuvre_architectes, bet_technique_fluides, bet_structure, bet_securite_incendie, bureau_controle, opc, amo_hqe",
                "- dans calendrier_validite : duree_previsionnelle_travaux, delai_validite_offres, date_limite_remise_offres",
                "- dans conditions_contractuelles_majeures : nature_forme_marche, retenues_garantie_cautions, modalites_delais_paiement, assurance_trc",
                "- dans dispositions_generales_coordination : objet_limites_prestations, documents_notes_plans_a_fournir, coordination_autres_corps_etat",
                "- dans plomberie_sanitaire_ecs : bases_calcul_debits_hypotheses, materiaux_tubes_vannes_accessoires, reseaux_distribution_calorifugeage, systemes_evacuation, appareillage_sanitaire, production_ecs",
                "- dans genie_climatique : systemes_production_energie, unites_exterieures_interieures, reseaux_aerauliques, regulation_automatismes_gtc, vmc_air_neuf",
                "- dans protection_incendie_desenfumage : reseaux_incendie, moyens_secours, systemes_desenfumage, resistance_feu_conduits",
                "- dans equipements_pompage_specifiques : stations_relevage_surpression, filtration_traitement_bassins",
                "- dans execution_qualite_environnement : modes_operatoires_regles_art, normes_reglements_conformite, exigences_confort",
                "- dans controles_essais_receptions : epreuves_etancheite_pression, essais_performance, reception_provisoire_definitive, garanties",
                "- chaque champ simple doit etre un objet {\"value\":\"\",\"source\":\"\",\"evidence\":\"\",\"confidence\":\"\"}",
                "- chaque champ technique doit etre un tableau d'objets {\"text\":\"\",\"source\":\"\"}",
                "- points_cles, points_de_vigilance, champs_non_trouves, zones_d_ambiguite doivent etre des tableaux de chaines",
                "",
                "SORTIE ATTENDUE DANS LE JSON :",
                "- renseigne tous les blocs demandes par le schema",
                "- remplis points_cles avec 5 a 10 bullets maximum : systemes techniques principaux, contraintes importantes, elements structurants",
                "- dans la fiche identite, sois plus affirmatif sur le nom du projet, la MOA, la localisation, la surface du terrain, la SHOB et les conditions contractuelles lorsqu'elles sont clairement confirmees dans la piece",
                "- dans les champs FieldValue : value = texte final propre ; source = nom du document ; evidence = citation courte ou formulation source ; confidence = elevee|moyenne|faible|non_trouve",
                "- pour les sections techniques, chaque snippet doit etre un resume metier court et utile, pas un copier-coller brut",
                "",
                "Retourne uniquement un JSON valide conforme au schema fourni.",
                "Projet : " + projectName,
                "Piece analysee : " + document.name + " | type local=" + document.type_document + " | confiance=" + document.confiance_type
            };

            return string.Join("\n", lines);
        }

        private static Dictionary<string, object> BuildGeminiResponseSchema()
        {
            return ObjectSchema(new Dictionary<string, object>
            {
                { "informations_generales", FieldBlockSchema("nom_projet", "objet_consultation", "situation_geographique", "surface_terrain", "consistance_projet", "superficies_globales_shob") },
                { "intervenants_principaux", FieldBlockSchema("maitrise_ouvrage", "maitrise_ouvrage_deleguee", "maitrise_oeuvre_architectes", "bet_technique_fluides", "bet_structure", "bet_securite_incendie", "bureau_controle", "opc", "amo_hqe") },
                { "calendrier_validite", FieldBlockSchema("duree_previsionnelle_travaux", "delai_validite_offres", "date_limite_remise_offres") },
                { "conditions_contractuelles_majeures", FieldBlockSchema("nature_forme_marche", "retenues_garantie_cautions", "modalites_delais_paiement", "assurance_trc") },
                { "dispositions_generales_coordination", SnippetBlockSchema("objet_limites_prestations", "documents_notes_plans_a_fournir", "coordination_autres_corps_etat") },
                { "plomberie_sanitaire_ecs", SnippetBlockSchema("bases_calcul_debits_hypotheses", "materiaux_tubes_vannes_accessoires", "reseaux_distribution_calorifugeage", "systemes_evacuation", "appareillage_sanitaire", "production_ecs") },
                { "genie_climatique", SnippetBlockSchema("systemes_production_energie", "unites_exterieures_interieures", "reseaux_aerauliques", "regulation_automatismes_gtc", "vmc_air_neuf") },
                { "protection_incendie_desenfumage", SnippetBlockSchema("reseaux_incendie", "moyens_secours", "systemes_desenfumage", "resistance_feu_conduits") },
                { "equipements_pompage_specifiques", SnippetBlockSchema("stations_relevage_surpression", "filtration_traitement_bassins") },
                { "execution_qualite_environnement", SnippetBlockSchema("modes_operatoires_regles_art", "normes_reglements_conformite", "exigences_confort") },
                { "controles_essais_receptions", SnippetBlockSchema("epreuves_etancheite_pression", "essais_performance", "reception_provisoire_definitive", "garanties") },
                { "points_cles", StringArraySchema() },
                { "points_de_vigilance", StringArraySchema() },
                { "champs_non_trouves", StringArraySchema() },
                { "zones_d_ambiguite", StringArraySchema() }
            });
        }

        private static Dictionary<string, object> FieldBlockSchema(params string[] keys)
        {
            return ObjectSchema(keys.ToDictionary(k => k, k => (object)FieldSchema()));
        }

        private static Dictionary<string, object> SnippetBlockSchema(params string[] keys)
        {
            return ObjectSchema(keys.ToDictionary(k => k, k => (object)SnippetArraySchema()));
        }

        private static Dictionary<string, object> FieldSchema()
        {
            return ObjectSchema(new Dictionary<string, object>
            {
                { "value", StringSchema() },
                { "source", StringSchema() },
                { "evidence", StringSchema() },
                { "confidence", StringSchema() }
            });
        }

        private static Dictionary<string, object> SnippetArraySchema()
        {
            return new Dictionary<string, object>
            {
                { "type", "array" },
                { "items", ObjectSchema(new Dictionary<string, object>
                    {
                        { "text", StringSchema() },
                        { "source", StringSchema() }
                    })
                }
            };
        }

        private static Dictionary<string, object> StringArraySchema()
        {
            return new Dictionary<string, object>
            {
                { "type", "array" },
                { "items", StringSchema() }
            };
        }

        private static Dictionary<string, object> StringSchema()
        {
            return new Dictionary<string, object> { { "type", "string" } };
        }

        private static Dictionary<string, object> ObjectSchema(Dictionary<string, object> properties)
        {
            return new Dictionary<string, object>
            {
                { "type", "object" },
                { "properties", properties }
            };
        }

        private static string PostJson(string url, string json, string contentType)
        {
            ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
            ServicePointManager.Expect100Continue = false;
            var payloadBytes = new UTF8Encoding(false).GetBytes(json);
            Exception lastError = null;

            for (var attempt = 0; attempt < 4; attempt++)
            {
                var request = (HttpWebRequest)WebRequest.Create(url);
                request.Method = "POST";
                request.ContentType = contentType;
                request.Accept = "application/json";
                request.Proxy = WebRequest.DefaultWebProxy;
                if (request.Proxy != null)
                {
                    request.Proxy.Credentials = CredentialCache.DefaultCredentials;
                }
                request.Timeout = 180000;
                request.ReadWriteTimeout = 180000;
                request.KeepAlive = false;
                request.ProtocolVersion = HttpVersion.Version11;
                request.AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate;

                try
                {
                    using (var requestStream = request.GetRequestStream())
                    {
                        requestStream.Write(payloadBytes, 0, payloadBytes.Length);
                    }

                    using (var response = (HttpWebResponse)request.GetResponse())
                    using (var responseStream = response.GetResponseStream())
                    using (var reader = new StreamReader(responseStream ?? Stream.Null, Encoding.UTF8))
                    {
                        return reader.ReadToEnd();
                    }
                }
                catch (WebException ex)
                {
                    lastError = ex;
                    var details = string.Empty;
                    HttpStatusCode? statusCode = null;
                    if (ex.Response != null)
                    {
                        using (var response = (HttpWebResponse)ex.Response)
                        using (var responseStream = response.GetResponseStream())
                        using (var reader = new StreamReader(responseStream ?? Stream.Null, Encoding.UTF8))
                        {
                            statusCode = response.StatusCode;
                            details = reader.ReadToEnd();
                        }
                    }

                    if (!string.IsNullOrWhiteSpace(details))
                    {
                        var retryDelayMs = ExtractRetryDelayMilliseconds(details);
                        var isQuotaError = (statusCode.HasValue && (int)statusCode.Value == 429) ||
                            details.IndexOf("\"status\": \"RESOURCE_EXHAUSTED\"", StringComparison.OrdinalIgnoreCase) >= 0 ||
                            details.IndexOf("quota exceeded", StringComparison.OrdinalIgnoreCase) >= 0;
                        var isUnavailableError = (statusCode.HasValue && (int)statusCode.Value == 503) ||
                            details.IndexOf("\"status\": \"UNAVAILABLE\"", StringComparison.OrdinalIgnoreCase) >= 0 ||
                            details.IndexOf("\"code\": 503", StringComparison.OrdinalIgnoreCase) >= 0 ||
                            details.IndexOf("high demand", StringComparison.OrdinalIgnoreCase) >= 0;

                        if (isQuotaError && retryDelayMs > 0 && attempt < 3)
                        {
                            System.Threading.Thread.Sleep(retryDelayMs + 1000);
                            continue;
                        }

                        if (isUnavailableError && attempt < 3)
                        {
                            var backoffMs = retryDelayMs > 0
                                ? retryDelayMs + 1000
                                : (int)Math.Min(8000, 1200 * Math.Pow(2, attempt));
                            System.Threading.Thread.Sleep(backoffMs);
                            continue;
                        }

                        throw new InvalidOperationException("Erreur Gemini API: " + details);
                    }

                    var retryable =
                        ex.Status == WebExceptionStatus.ReceiveFailure ||
                        ex.Status == WebExceptionStatus.ConnectionClosed ||
                        ex.Status == WebExceptionStatus.KeepAliveFailure ||
                        ex.Status == WebExceptionStatus.Timeout ||
                        ex.Status == WebExceptionStatus.SecureChannelFailure ||
                        ex.Status == WebExceptionStatus.SendFailure;

                    if (retryable && attempt < 3)
                    {
                        var backoffMs = (int)Math.Min(8000, 1200 * Math.Pow(2, attempt));
                        System.Threading.Thread.Sleep(backoffMs);
                        continue;
                    }

                    throw new InvalidOperationException("Erreur Gemini API: " + ex.Message);
                }
            }

            throw new InvalidOperationException("Erreur Gemini API: " + (lastError != null ? lastError.Message : "echec reseau inconnu"));
        }

        private static int ExtractRetryDelayMilliseconds(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return 0;
            }

            var retryInfoMatch = Regex.Match(value, "\"retryDelay\"\\s*:\\s*\"(?<seconds>[0-9]+(?:\\.[0-9]+)?)s\"", RegexOptions.IgnoreCase);
            if (!retryInfoMatch.Success)
            {
                retryInfoMatch = Regex.Match(value, "Please retry in\\s+(?<seconds>[0-9]+(?:\\.[0-9]+)?)s", RegexOptions.IgnoreCase);
            }

            double seconds;
            if (!retryInfoMatch.Success || !double.TryParse(retryInfoMatch.Groups["seconds"].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out seconds))
            {
                return 0;
            }

            return Math.Max(0, (int)Math.Ceiling(seconds * 1000.0));
        }

        private static void TryDelete(string path)
        {
            try
            {
                if (!string.IsNullOrWhiteSpace(path) && File.Exists(path))
                {
                    File.Delete(path);
                }
            }
            catch
            {
            }
        }

        private static string FieldText(FieldValue value)
        {
            return value != null && !string.IsNullOrWhiteSpace(value.value) ? CleanWhitespace(value.value) : string.Empty;
        }

        private static string SnippetText(List<Snippet> snippets)
        {
            return snippets != null && snippets.Count > 0
                ? CleanWhitespace(string.Join(" ; ", snippets.Select(x => x.text).Where(x => !string.IsNullOrWhiteSpace(x))))
                : string.Empty;
        }

        private static void AddIfValue(List<string> lines, string label, string value)
        {
            if (!string.IsNullOrWhiteSpace(value))
            {
                lines.Add("- " + label + " : " + value);
            }
        }

        private static string EscapeMarkdownCell(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return string.Empty;
            }

            return CleanWhitespace(value)
                .Replace("\\", "\\\\")
                .Replace("|", "\\|")
                .Replace("\r", " ")
                .Replace("\n", "<br>");
        }

        private static void AddTableRowIfValue(List<string> lines, string label, string value)
        {
            if (!string.IsNullOrWhiteSpace(value))
            {
                lines.Add("| " + EscapeMarkdownCell(label) + " | " + EscapeMarkdownCell(value) + " |");
            }
        }

        private static bool HasVisibleContent(params string[] values)
        {
            return values.Any(x => !string.IsNullOrWhiteSpace(x));
        }

        private static void AddHeader(List<string> lines, ref int index, string title)
        {
            lines.Add("");
            lines.Add("## " + index + ". " + title);
            index++;
        }

        private static string FriendlyFieldLabel(string label)
        {
            switch (CanonicalFieldKey(label))
            {
                case "nom projet":
                    return "Nom du projet";
                case "objet consultation":
                case "objet du projet":
                    return "Objet du projet";
                case "situation geographique":
                case "localisation":
                    return "Localisation";
                case "surface terrain":
                    return "Surface du terrain";
                case "consistance projet":
                case "consistance du projet":
                    return "Consistance du projet";
                case "maitrise ouvrage":
                case "maitre d ouvrage":
                    return "Maitrise d'ouvrage";
                case "maitrise ouvrage deleguee":
                    return "Maitrise d'ouvrage deleguee";
                case "architecte maitrise d oeuvre":
                case "maitrise oeuvre architectes":
                    return "Architecte / MOE";
                case "bet technique fluides":
                    return "BET Technique / Fluides";
                case "bet structure":
                    return "BET Structure";
                case "bet securite incendie":
                    return "BET Securite Incendie";
                case "bureau controle":
                    return "Bureau de controle";
                case "opc":
                    return "OPC";
                case "amo hqe":
                    return "AMO HQE";
                case "delai validite offres":
                    return "Validite des offres";
                case "date limite remise offres":
                case "date limite de remise des offres":
                    return "Date limite de remise des offres";
                case "duree previsionnelle travaux":
                    return "Duree des travaux";
                case "nature forme marche":
                    return "Nature et forme du marche";
                case "assurance trc":
                    return "Assurance TRC";
                default:
                    return CleanWhitespace(label);
            }
        }

        private static string FormatVerificationNote(string message)
        {
            var clean = CleanWhitespace(message);
            var match = Regex.Match(clean, @"^Verification recommandee sur (?<label>.+?)\s*:\s*(?<detail>.+?)(?:\.)?$", RegexOptions.IgnoreCase);
            if (!match.Success)
            {
                return clean;
            }

            var label = FriendlyFieldLabel(match.Groups["label"].Value);
            var detail = match.Groups["detail"].Value.Trim().TrimEnd('.');
            return label + " : " + detail + ".";
        }

        private static List<string> BuildVisiblePointsCles(DossierSchema schema)
        {
            var lowSignalPrefixes = new[]
            {
                "objet :",
                "localisation :",
                "maitrise d'ouvrage :",
                "maitrise d oeuvre :",
                "maitrise d'oeuvre :",
                "architecte :",
                "consistance :"
            };

            var points = (schema.points_cles ?? new List<string>())
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .Where(x => !x.StartsWith("System.Collections.Generic.Dictionary", StringComparison.Ordinal))
                .Where(x => !lowSignalPrefixes.Any(prefix => Normalize(x).StartsWith(Normalize(prefix), StringComparison.Ordinal)))
                .GroupBy(CanonicalFieldKey)
                .Select(group => group.First())
                .ToList();

            var climateText = string.Join(" ; ",
                (schema.genie_climatique["systemes_production_energie"] ?? new List<Snippet>()).Select(x => x.text)
                .Concat((schema.genie_climatique["unites_exterieures_interieures"] ?? new List<Snippet>()).Select(x => x.text)));
            var fireText = string.Join(" ; ", (schema.protection_incendie_desenfumage["resistance_feu_conduits"] ?? new List<Snippet>()).Select(x => x.text));
            var climateNorm = Normalize(climateText);
            var fireNorm = Normalize(fireText);

            if (climateNorm.Contains("r410a") && climateNorm.Contains("r32"))
            {
                points.Add("Systeme VRV utilisant le fluide frigorigene R410A ou R32 selon les equipements et sections du dossier.");
            }
            else if (climateNorm.Contains("r410a"))
            {
                points.Add("Systeme VRV utilisant le fluide frigorigene R410A.");
            }
            else if (climateNorm.Contains("r32"))
            {
                points.Add("Systeme VRV utilisant le fluide frigorigene R32.");
            }

            if ((fireNorm.Contains("2h") || fireNorm.Contains("2 heures")) && (fireNorm.Contains("local") || fireNorm.Contains("risque")))
            {
                points.Add("Desenfumage et communications entre locaux a risque avec exigences de gaines coupe-feu 2 heures.");
            }

            return points
                .GroupBy(CanonicalFieldKey)
                .Select(group => group.First())
                .Take(8)
                .ToList();
        }

        private static List<string> BuildVerificationNotes(DossierSchema schema)
        {
            return (schema.zones_d_ambiguite ?? new List<string>())
                .Select(FormatVerificationNote)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .Where(x =>
                {
                    var normalized = CanonicalFieldKey(x);
                    if (normalized.StartsWith("maitrise d ouvrage") && HasFieldValue(schema.intervenants_principaux, "maitrise_ouvrage"))
                    {
                        return false;
                    }
                    if (normalized.StartsWith("localisation") && HasFieldValue(schema.informations_generales, "situation_geographique"))
                    {
                        return false;
                    }
                    if (normalized.StartsWith("nom du projet") && HasFieldValue(schema.informations_generales, "nom_projet"))
                    {
                        return false;
                    }
                    if (normalized.StartsWith("surface du terrain") && HasFieldValue(schema.informations_generales, "surface_terrain"))
                    {
                        return false;
                    }
                    if (normalized.StartsWith("superficies globales shob") && HasFieldValue(schema.informations_generales, "superficies_globales_shob"))
                    {
                        return false;
                    }
                    if ((normalized.StartsWith("objet du projet") || normalized.StartsWith("consistance du projet"))
                        && HasFieldValue(schema.informations_generales, "objet_consultation")
                        && HasFieldValue(schema.informations_generales, "consistance_projet"))
                    {
                        return false;
                    }
                    return true;
                })
                .GroupBy(CanonicalFieldKey)
                .Select(group => group.First())
                .Take(6)
                .ToList();
        }

        private static string FindVerificationDetail(IEnumerable<string> ambiguities, string label)
        {
            var expected = CanonicalFieldKey(FriendlyFieldLabel(label));
            foreach (var item in ambiguities ?? Enumerable.Empty<string>())
            {
                var clean = CleanWhitespace(item);
                var match = Regex.Match(clean, @"^Verification recommandee sur (?<label>.+?)\s*:\s*(?<detail>.+?)(?:\.)?$", RegexOptions.IgnoreCase);
                if (!match.Success)
                {
                    continue;
                }

                var current = CanonicalFieldKey(FriendlyFieldLabel(match.Groups["label"].Value));
                if (current == expected)
                {
                    return CleanWhitespace(match.Groups["detail"].Value.Trim().TrimEnd('.'));
                }
            }

            return string.Empty;
        }

        private static string BuildIdentityFieldDisplay(DossierSchema schema, string ambiguityLabel, FieldValue value, bool includeAmbiguityWhenResolved = false)
        {
            var resolved = FieldText(value);
            var detail = FindVerificationDetail(schema.zones_d_ambiguite, ambiguityLabel);
            if (includeAmbiguityWhenResolved && !string.IsNullOrWhiteSpace(detail))
            {
                if (detail.IndexOf("(d'apres", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    return detail;
                }

                if (detail.IndexOf(" vs ", StringComparison.OrdinalIgnoreCase) >= 0 && !string.IsNullOrWhiteSpace(resolved))
                {
                    return resolved;
                }
            }
            if (!string.IsNullOrWhiteSpace(resolved))
            {
                return resolved;
            }

            return includeAmbiguityWhenResolved && !string.IsNullOrWhiteSpace(detail) ? detail : resolved;
        }

        private static void AddSection(List<string> lines, string title, params KeyValuePair<string, string>[] bullets)
        {
            var visibleBullets = bullets.Where(x => !string.IsNullOrWhiteSpace(x.Value)).ToList();
            if (!visibleBullets.Any())
            {
                return;
            }

            lines.Add("");
            lines.Add(title);
            lines.AddRange(visibleBullets.Select(x => "- " + x.Key + " : " + x.Value));
        }

        private static string BuildProfessionalDetailText(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return string.Empty;
            }

            var clauses = Regex.Split(value, @"\s*;\s*")
                .Select(x => CleanWhitespace(x).Trim(' ', '.', ';', ':'))
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .GroupBy(CanonicalFieldKey)
                .Select(group => group.First())
                .ToList();

            if (!clauses.Any())
            {
                return string.Empty;
            }

            var selected = new List<string>();
            var totalLength = 0;
            foreach (var clause in clauses)
            {
                if (selected.Count >= 3)
                {
                    break;
                }

                var projectedLength = totalLength + clause.Length + (selected.Any() ? 3 : 0);
                if (selected.Any() && projectedLength > 520)
                {
                    break;
                }

                selected.Add(clause);
                totalLength = projectedLength;
            }

            if (!selected.Any())
            {
                selected.Add(clauses.First());
            }

            var joined = string.Join(" ; ", selected);
            return Regex.IsMatch(joined, @"[\.!?]$") ? joined : joined + ".";
        }

        private static void AddDetailedSection(List<string> lines, ref int index, string title, params KeyValuePair<string, string>[] bullets)
        {
            var visibleBullets = bullets
                .Select(x => new KeyValuePair<string, string>(x.Key, BuildProfessionalDetailText(x.Value)))
                .Where(x => !string.IsNullOrWhiteSpace(x.Value))
                .ToList();

            if (!visibleBullets.Any())
            {
                return;
            }

            AddHeader(lines, ref index, title);
            lines.AddRange(visibleBullets.Select(x => "- " + x.Key + " : " + x.Value));
        }

        private static List<string> BuildVisibleWarnings(IEnumerable<string> warnings)
        {
            return (warnings ?? Enumerable.Empty<string>())
                .Select(CleanWhitespace)
                .Where(x => !string.IsNullOrWhiteSpace(x))
                .GroupBy(CanonicalFieldKey)
                .Select(group => group.First())
                .Take(6)
                .ToList();
        }

        private static List<string> BuildSyntheseWarnings(DossierSchema schema)
        {
            return BuildVisibleWarnings(schema.points_de_vigilance)
                .Where(x =>
                {
                    var normalized = Normalize(x);

                    if ((normalized.Contains("intervenants")
                            || normalized.Contains("maitrise d'oeuvre")
                            || normalized.Contains("architecte")
                            || normalized.Contains("bet structure")
                            || normalized.Contains("bet fluide")
                            || normalized.Contains("bet technique")
                            || normalized.Contains("bet securite")
                            || normalized.Contains("bureau de controle"))
                        && (normalized.Contains("pas explicitement")
                            || normalized.Contains("pas mention")
                            || normalized.Contains("non mention")
                            || normalized.Contains("non renseigne")
                            || normalized.Contains("ne sont pas")
                            || normalized.Contains("n'est pas")))
                    {
                        var hasIdentityIntervenants =
                            HasFieldValue(schema.intervenants_principaux, "maitrise_oeuvre_architectes")
                            || HasFieldValue(schema.intervenants_principaux, "bet_technique_fluides")
                            || HasFieldValue(schema.intervenants_principaux, "bet_structure")
                            || HasFieldValue(schema.intervenants_principaux, "bet_securite_incendie")
                            || HasFieldValue(schema.intervenants_principaux, "bureau_controle");
                        if (hasIdentityIntervenants)
                        {
                            return false;
                        }
                    }

                    if ((normalized.Contains("delai de validite des offres")
                            || normalized.Contains("validite des offres"))
                        && (normalized.Contains("pas present")
                            || normalized.Contains("pas precise")
                            || normalized.Contains("non present")
                            || normalized.Contains("non precise")
                            || normalized.Contains("non renseigne")
                            || normalized.Contains("ne sont pas presents")
                            || normalized.Contains("n'est pas")))
                    {
                        if (HasFieldValue(schema.calendrier_validite, "delai_validite_offres"))
                        {
                            return false;
                        }
                    }

                    return true;
                })
                .ToList();
        }

        private static string RenderIdentite(DossierSchema schema)
        {
            var lines = new List<string> { "# Identite du Projet" };
            var sectionIndex = 1;

            var nomProjet = BuildIdentityFieldDisplay(schema, "nom du projet", schema.informations_generales["nom_projet"]);
            var objet = FieldText(schema.informations_generales["objet_consultation"]);
            var localisation = BuildIdentityFieldDisplay(schema, "localisation", schema.informations_generales["situation_geographique"]);
            var surfaceTerrain = BuildIdentityFieldDisplay(schema, "surface du terrain", schema.informations_generales["surface_terrain"]);
            var consistance = BuildIdentityFieldDisplay(schema, "consistance du projet", schema.informations_generales["consistance_projet"]);
            var shob = BuildIdentityFieldDisplay(schema, "superficies globales shob", schema.informations_generales["superficies_globales_shob"]);
            if (HasVisibleContent(nomProjet, objet, localisation, surfaceTerrain, consistance, shob))
            {
                AddHeader(lines, ref sectionIndex, "Informations generales");
                AddIfValue(lines, "Nom du projet", nomProjet);
                AddIfValue(lines, "Objet de la consultation", objet);
                AddIfValue(lines, "Situation geographique et localisation", localisation);
                AddIfValue(lines, "Surface du terrain", surfaceTerrain);
                AddIfValue(lines, "Consistance du projet et typologie des batiments", consistance);
                AddIfValue(lines, "Superficies globales (SHOB)", shob);
            }

            var moa = BuildIdentityFieldDisplay(schema, "maitrise d'ouvrage", schema.intervenants_principaux["maitrise_ouvrage"]);
            var moaDeleguee = FieldText(schema.intervenants_principaux["maitrise_ouvrage_deleguee"]);
            var moe = BuildIdentityFieldDisplay(schema, "architecte / maitrise d'oeuvre", schema.intervenants_principaux["maitrise_oeuvre_architectes"], true);
            var betFluides = BuildIdentityFieldDisplay(schema, "BET technique / fluides", schema.intervenants_principaux["bet_technique_fluides"], true);
            var betStructure = BuildIdentityFieldDisplay(schema, "BET structure", schema.intervenants_principaux["bet_structure"]);
            var betIncendie = BuildIdentityFieldDisplay(schema, "BET securite incendie", schema.intervenants_principaux["bet_securite_incendie"]);
            var controle = BuildIdentityFieldDisplay(schema, "bureau de controle", schema.intervenants_principaux["bureau_controle"]);
            var opc = FieldText(schema.intervenants_principaux["opc"]);
            var amoHqe = FieldText(schema.intervenants_principaux["amo_hqe"]);
            if (HasVisibleContent(moa, moaDeleguee, moe, betFluides, betStructure, betIncendie, controle, opc, amoHqe))
            {
                AddHeader(lines, ref sectionIndex, "Intervenants principaux");
                lines.Add("| Intervenant | Valeur |");
                lines.Add("| --- | --- |");
                AddTableRowIfValue(lines, "MOA", moa);
                AddTableRowIfValue(lines, "MOA deleguee / Developpeurs", moaDeleguee);
                AddTableRowIfValue(lines, "Architecte / MOE", moe);
                AddTableRowIfValue(lines, "BET Technique / Fluides", betFluides);
                AddTableRowIfValue(lines, "BET Structure", betStructure);
                AddTableRowIfValue(lines, "BET Securite Incendie", betIncendie);
                AddTableRowIfValue(lines, "Bureau de controle", controle);
                AddTableRowIfValue(lines, "OPC", opc);
                AddTableRowIfValue(lines, "AMO HQE", amoHqe);
            }

            var duree = FieldText(schema.calendrier_validite["duree_previsionnelle_travaux"]);
            var validite = FieldText(schema.calendrier_validite["delai_validite_offres"]);
            var dateLimite = FieldText(schema.calendrier_validite["date_limite_remise_offres"]);
            if (HasVisibleContent(duree, validite, dateLimite))
            {
                AddHeader(lines, ref sectionIndex, "Calendrier et validite");
                AddIfValue(lines, "Duree previsionnelle des travaux", duree);
                AddIfValue(lines, "Date limite de remise des offres", dateLimite);
                AddIfValue(lines, "Delai de validite des offres", validite);
            }

            var marche = FieldText(schema.conditions_contractuelles_majeures["nature_forme_marche"]);
            var garantie = FieldText(schema.conditions_contractuelles_majeures["retenues_garantie_cautions"]);
            var paiement = FieldText(schema.conditions_contractuelles_majeures["modalites_delais_paiement"]);
            var assuranceTrc = FieldText(schema.conditions_contractuelles_majeures["assurance_trc"]);
            if (HasVisibleContent(marche, garantie, paiement, assuranceTrc))
            {
                AddHeader(lines, ref sectionIndex, "Conditions contractuelles majeures");
                AddIfValue(lines, "Nature et forme du marche", marche);
                AddIfValue(lines, "Retenues de garantie et cautions", garantie);
                AddIfValue(lines, "Modalites et delais de paiement", paiement);
                AddIfValue(lines, "Assurance TRC", assuranceTrc);
            }

            var pointsCles = BuildVisiblePointsCles(schema);
            if (pointsCles.Any())
            {
                AddHeader(lines, ref sectionIndex, "Points cles");
                lines.AddRange(pointsCles.Select(x => "- " + x));
            }

            var pointsAConfirmer = BuildVerificationNotes(schema);
            if (pointsAConfirmer.Any())
            {
                AddHeader(lines, ref sectionIndex, "Points a confirmer");
                lines.AddRange(pointsAConfirmer.Select(x => "- " + x));
            }

            return string.Join(Environment.NewLine, lines);
        }

        private static string RenderSynthese(DossierSchema schema)
        {
            var lines = new List<string> { "# Synthese detaillee professionnelle" };
            var sectionIndex = 1;

            AddDetailedSection(lines, ref sectionIndex, "Dispositions generales et coordination",
                new KeyValuePair<string, string>("Objet et limites des prestations du lot fluides", SnippetText(schema.dispositions_generales_coordination["objet_limites_prestations"])),
                new KeyValuePair<string, string>("Documents, notes de calcul et plans a fournir", SnippetText(schema.dispositions_generales_coordination["documents_notes_plans_a_fournir"])),
                new KeyValuePair<string, string>("Coordination avec les autres corps d'etat", SnippetText(schema.dispositions_generales_coordination["coordination_autres_corps_etat"])));

            AddDetailedSection(lines, ref sectionIndex, "Plomberie sanitaire et production d'eau chaude",
                new KeyValuePair<string, string>("Bases de calcul, debits et hypotheses de simultaneite", SnippetText(schema.plomberie_sanitaire_ecs["bases_calcul_debits_hypotheses"])),
                new KeyValuePair<string, string>("Provenance et qualite des materiaux", SnippetText(schema.plomberie_sanitaire_ecs["materiaux_tubes_vannes_accessoires"])),
                new KeyValuePair<string, string>("Reseaux de distribution et calorifugeage", SnippetText(schema.plomberie_sanitaire_ecs["reseaux_distribution_calorifugeage"])),
                new KeyValuePair<string, string>("Systemes d'evacuation", SnippetText(schema.plomberie_sanitaire_ecs["systemes_evacuation"])),
                new KeyValuePair<string, string>("Appareillage sanitaire", SnippetText(schema.plomberie_sanitaire_ecs["appareillage_sanitaire"])),
                new KeyValuePair<string, string>("Production d'ECS solaire / appoint", SnippetText(schema.plomberie_sanitaire_ecs["production_ecs"])));

            AddDetailedSection(lines, ref sectionIndex, "Genie climatique (climatisation et ventilation)",
                new KeyValuePair<string, string>("Systemes de production d'energie (VRV / VRF)", SnippetText(schema.genie_climatique["systemes_production_energie"])),
                new KeyValuePair<string, string>("Unites exterieures et interieures", SnippetText(schema.genie_climatique["unites_exterieures_interieures"])),
                new KeyValuePair<string, string>("Reseaux aerauliques", SnippetText(schema.genie_climatique["reseaux_aerauliques"])),
                new KeyValuePair<string, string>("Regulation, automatismes et GTC", SnippetText(schema.genie_climatique["regulation_automatismes_gtc"])),
                new KeyValuePair<string, string>("VMC et traitement d'air neuf", SnippetText(schema.genie_climatique["vmc_air_neuf"])));

            AddDetailedSection(lines, ref sectionIndex, "Protection contre l'incendie et desenfumage",
                new KeyValuePair<string, string>("Reseaux d'incendie (RIA et colonnes seches)", SnippetText(schema.protection_incendie_desenfumage["reseaux_incendie"])),
                new KeyValuePair<string, string>("Moyens de secours", SnippetText(schema.protection_incendie_desenfumage["moyens_secours"])),
                new KeyValuePair<string, string>("Systemes de desenfumage mecanique", SnippetText(schema.protection_incendie_desenfumage["systemes_desenfumage"])),
                new KeyValuePair<string, string>("Prescriptions de resistance au feu des conduits", SnippetText(schema.protection_incendie_desenfumage["resistance_feu_conduits"])));

            AddDetailedSection(lines, ref sectionIndex, "Equipements de pompage et specifiques",
                new KeyValuePair<string, string>("Stations de relevage et surpression d'eau potable", SnippetText(schema.equipements_pompage_specifiques["stations_relevage_surpression"])),
                new KeyValuePair<string, string>("Filtration et traitement des bassins / piscines", SnippetText(schema.equipements_pompage_specifiques["filtration_traitement_bassins"])));

            AddDetailedSection(lines, ref sectionIndex, "Execution, qualite et environnement",
                new KeyValuePair<string, string>("Modes operatoires et regles de l'art", SnippetText(schema.execution_qualite_environnement["modes_operatoires_regles_art"])),
                new KeyValuePair<string, string>("Normes, reglements et conformite NF / DTU", SnippetText(schema.execution_qualite_environnement["normes_reglements_conformite"])),
                new KeyValuePair<string, string>("Exigences de confort acoustique et thermique", SnippetText(schema.execution_qualite_environnement["exigences_confort"])));

            AddDetailedSection(lines, ref sectionIndex, "Controles, essais et receptions",
                new KeyValuePair<string, string>("Epreuves d'etancheite et de pression", SnippetText(schema.controles_essais_receptions["epreuves_etancheite_pression"])),
                new KeyValuePair<string, string>("Essais de performance des equipements frigorifiques et aerauliques", SnippetText(schema.controles_essais_receptions["essais_performance"])),
                new KeyValuePair<string, string>("Procedures de reception provisoire et definitive", SnippetText(schema.controles_essais_receptions["reception_provisoire_definitive"])),
                new KeyValuePair<string, string>("Periodes et conditions de garantie", SnippetText(schema.controles_essais_receptions["garanties"])));

            AddDetailedSection(lines, ref sectionIndex, "Cadre administratif et intervenants",
                new KeyValuePair<string, string>("Architecte / maitrise d'oeuvre", FieldText(schema.intervenants_principaux["maitrise_oeuvre_architectes"])),
                new KeyValuePair<string, string>("BET technique / fluides", FieldText(schema.intervenants_principaux["bet_technique_fluides"])),
                new KeyValuePair<string, string>("BET structure", FieldText(schema.intervenants_principaux["bet_structure"])),
                new KeyValuePair<string, string>("BET securite incendie", FieldText(schema.intervenants_principaux["bet_securite_incendie"])),
                new KeyValuePair<string, string>("Bureau de controle", FieldText(schema.intervenants_principaux["bureau_controle"])),
                new KeyValuePair<string, string>("Duree previsionnelle des travaux", FieldText(schema.calendrier_validite["duree_previsionnelle_travaux"])),
                new KeyValuePair<string, string>("Delai de validite des offres", FieldText(schema.calendrier_validite["delai_validite_offres"])),
                new KeyValuePair<string, string>("Date limite de remise des offres", FieldText(schema.calendrier_validite["date_limite_remise_offres"])));

            var pointsAConfirmer = BuildVerificationNotes(schema);
            if (pointsAConfirmer.Any())
            {
                AddHeader(lines, ref sectionIndex, "Points a confirmer");
                lines.AddRange(pointsAConfirmer.Select(x => "- " + x));
            }

            var warnings = BuildSyntheseWarnings(schema);
            if (warnings.Any())
            {
                AddHeader(lines, ref sectionIndex, "Points de vigilance");
                lines.AddRange(warnings.Select(x => "- " + x));
            }

            return string.Join(Environment.NewLine, lines);
        }

        private static AnalysisResult AnalyzeFolder(string folder, string outputRoot, Options options)
        {
            var documents = ReadDocuments(folder);
            var provider = (options.Provider ?? "gemini").ToLowerInvariant();
            DossierSchema schema;

            if (provider == "gemini")
            {
                if (string.IsNullOrWhiteSpace(options.ApiKey))
                {
                    throw new InvalidOperationException("GEMINI_API_KEY est requis pour --provider gemini. Utilisez --provider local pour le moteur local.");
                }
                schema = BuildSchemaWithGemini(folder, documents, options.ApiKey);
            }
            else
            {
                schema = BuildSchema(folder, documents);
            }

            var utf8 = new UTF8Encoding(true);

            var runFolderName = "run-" + DateTime.Now.ToString("yyyyMMdd-HHmmss-fff", CultureInfo.InvariantCulture);
            var outputFolder = Path.Combine(outputRoot, Slugify(Path.GetFileName(folder)), runFolderName);
            Directory.CreateDirectory(outputFolder);

            var identitePath = Path.Combine(outputFolder, "identite-projet.md");
            var synthesePath = Path.Combine(outputFolder, "synthese-detaillee.md");
            var identiteMarkdown = RenderIdentite(schema);
            var syntheseMarkdown = RenderSynthese(schema);

            File.WriteAllText(identitePath, identiteMarkdown, utf8);
            File.WriteAllText(synthesePath, syntheseMarkdown, utf8);

            return new AnalysisResult
            {
                project_name = Path.GetFileName(folder),
                input_folder = folder,
                output_folder = outputFolder,
                identite_path = identitePath,
                synthese_path = synthesePath,
                provider = provider,
                model = provider == "gemini" ? Options.GeminiDefaultModel : "local",
                schema = schema
            };
        }
        private static string BuildDebugDump(IEnumerable<DocumentRecord> documents)
        {
            var blocks = new List<string>();
            foreach (var doc in documents)
            {
                var block = new List<string>
                {
                    "=== " + doc.name + " ===",
                    "type=" + doc.type_document + " confidence=" + doc.confiance_type + " pages=" + doc.page_count,
                    "",
                    doc.preview ?? string.Empty,
                    ""
                };
                blocks.Add(string.Join(Environment.NewLine, block));
            }
            return string.Join(Environment.NewLine, blocks);
        }
    }
}
