
import json
import os
import requests

class GeminiService:
	def __init__(self, api_key=None, model="gemini-2.5-flash"):
		self.api_key = api_key or os.getenv("GEMINI_API_KEY")
		self.model = model
		self.base_url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"

	def generate(self, prompt: str, temperature=0.1, max_tokens=8192):
		if not self.api_key:
			return ""
		payload = {
			"contents": [{"role": "user", "parts": [{"text": prompt}]}],
			"generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
		}
		resp = requests.post(self.base_url, json=payload, timeout=60)
		resp.raise_for_status()
		data = resp.json()
		candidates = data.get("candidates") or []
		if not candidates:
			return ""
		parts = (candidates[0].get("content") or {}).get("parts") or []
		return "".join(p.get("text", "") for p in parts).strip()

	def synthesize_project(self, structured_input: dict, temperature=0.1, max_tokens=2048):
		prompt = (
			"Tu reçois des données structurées déjà extraites d'un dossier BTP. "
			"Ne ré-extrais pas depuis du texte brut. Synthétise uniquement une identité projet "
			"et un résumé court, en signalant les champs incertains. Retourne du JSON valide "
			"avec les clés project_identity, summary, risks, missing_fields.\n\n"
			f"Données structurées:\n{json.dumps(structured_input, ensure_ascii=False, default=str)}"
		)
		return self.generate(prompt, temperature=temperature, max_tokens=max_tokens)
