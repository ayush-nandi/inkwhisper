import type { SupportedLanguage } from '../services/books'

export function formatLanguageOption(lang: SupportedLanguage): string {
  if (lang.native_name === lang.english_name) {
    return lang.english_name
  }
  return `${lang.native_name} — ${lang.english_name}`
}

export function getLanguageBadge(
  code: string | null | undefined,
  languages: SupportedLanguage[],
): string {
  if (!code) {
    return ''
  }
  const match = languages.find((item) => item.code === code)
  if (!match) {
    return code
  }
  return match.native_name
}
