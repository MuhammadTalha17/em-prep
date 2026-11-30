/** Raw question as produced by the Python extraction script. */
export class ExtractedQuestionDto {
  question_text: string;
  choices: Record<string, string>;
  correct_answer: string;
  category: string;
  explanation: string;
  image_url: string | null;
  explanation_image_url: string | null;
  flags?: string[];
  extra_image_urls?: string[];
}

export class ExtractionReportDto {
  total_pages: number;
  pages_classified: number;
  page_types: { page: number; type: string; question?: number }[];
  unknown_pages: number[];
  questions_extracted: number;
  questions_flagged: number;
  flagged_indices: number[];
  flag_types_present: string[];
  seen_types: string[];
}

export class UploadPdfResponseDto {
  success: boolean;
  count: number;
  questions: ExtractedQuestionDto[];
  report?: ExtractionReportDto;
}
