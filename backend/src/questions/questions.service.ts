import { Injectable, Inject } from '@nestjs/common';
import { eq } from 'drizzle-orm';
import { questions } from '../db/schema';
import { CreateQuestionDto } from './dto/create-question.dto';
import { exec } from 'child_process';
import { promisify } from 'util';
import * as fs from 'fs/promises';
import { existsSync } from 'fs';
import * as path from 'path';
import {
  ExtractedQuestionDto,
  ExtractionReportDto,
  UploadPdfResponseDto,
} from './dto/upload-pdf.dto';
import { createClient } from '@supabase/supabase-js';

const execAsync = promisify(exec);

/** Image extensions → MIME types the storage upload may encounter. */
const IMAGE_MIME_TYPES: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.bmp': 'image/bmp',
  '.tiff': 'image/tiff',
  '.webp': 'image/webp',
};

@Injectable()
export class QuestionsService {
  private supabaseClient: any = null;

  constructor(@Inject('DB') private readonly db: any) {}

  /**
   * Lazily create the Supabase client so a missing/invalid config does not
   * crash the whole backend at bootstrap — image uploads are optional per
   * question (they degrade to image_url = null).
   */
  private get supabase(): any {
    if (!this.supabaseClient) {
      const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
      const key = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
      if (!url || !key) {
        throw new Error(
          'Supabase is not configured (NEXT_PUBLIC_SUPABASE_URL / NEXT_PUBLIC_SUPABASE_ANON_KEY missing)',
        );
      }
      this.supabaseClient = createClient(url, key);
    }
    return this.supabaseClient;
  }

  async createBulk(questionsData: CreateQuestionDto[]) {
    try {
      console.log('Received data:', JSON.stringify(questionsData, null, 2));

      const result = await this.db
        .insert(questions)
        .values(questionsData)
        .returning();

      return {
        success: true,
        count: result.length,
        questions: result,
      };
    } catch (error: any) {
      console.error('Error in createBulk:', error);
      throw new Error(
        `Failed to save questions: ${error.message}. ${error.cause ? `Cause: ${error.cause.message}` : ''}`,
      );
    }
  }

  async processPdfUpload(
    file: Express.Multer.File,
  ): Promise<UploadPdfResponseDto> {
    // 1. Per-upload working dir — isolates concurrent uploads from each other
    const timestamp = Date.now();
    const uploadDir = path.join(process.cwd(), 'temp', `${timestamp}`);
    await fs.mkdir(uploadDir, { recursive: true });

    const pdfPath = path.join(uploadDir, file.originalname);
    await fs.writeFile(pdfPath, file.buffer);

    const scriptPath = path.join(process.cwd(), 'scripts', 'pdf_to_excel.py');
    const jsonPath = path.join(uploadDir, 'questions_output.json');
    const reportPath = path.join(uploadDir, 'extraction_report.json');

    try {
      // Check if script exists
      try {
        await fs.access(scriptPath);
      } catch {
        throw new Error(`Python script not found at: ${scriptPath}`);
      }

      const pythonExe = this.resolvePythonExecutable();
      const { stdout, stderr } = await execAsync(
        `"${pythonExe}" "${scriptPath}" "${pdfPath}" "${jsonPath}" "${uploadDir}"`,
      );

      console.log('Python output:', stdout);
      if (stderr && stderr.trim()) {
        console.error('Python stderr:', stderr);
      }

      // 2. Read JSON output
      let questions: ExtractedQuestionDto[];
      try {
        const jsonData = await fs.readFile(jsonPath, 'utf-8');
        questions = JSON.parse(jsonData);
      } catch (e: any) {
        throw new Error(
          `Extraction output could not be read. The Python script may have failed. ${e.message}`,
        );
      }

      if (!Array.isArray(questions)) {
        throw new Error('Invalid JSON format: expected an array of questions');
      }
      if (questions.length === 0) {
        throw new Error('No questions were extracted from the PDF');
      }

      // 3. Upload images and replace local paths with storage URLs
      for (const question of questions) {
        if (question.image_url) {
          const imagePath = path.join(uploadDir, question.image_url);
          try {
            question.image_url = await this.uploadImageToSupabase(imagePath);
          } catch (e) {
            console.error(`Failed to upload image ${question.image_url}:`, e);
            question.image_url = null;
          }
        }
        if (question.explanation_image_url) {
          const imagePath = path.join(
            uploadDir,
            question.explanation_image_url,
          );
          try {
            question.explanation_image_url =
              await this.uploadImageToSupabase(imagePath);
          } catch (e) {
            console.error(
              `Failed to upload explanation image ${question.explanation_image_url}:`,
              e,
            );
            question.explanation_image_url = null;
          }
        }
        // Local paths of additional images are not usable by the frontend;
        // drop them (the primary image is preserved).
        delete question.extra_image_urls;
      }

      // 4. Extraction report (optional — script writes it on success)
      let report: ExtractionReportDto | undefined;
      try {
        report = JSON.parse(await fs.readFile(reportPath, 'utf-8'));
      } catch {
        report = undefined;
      }

      return {
        success: true,
        count: questions.length,
        questions,
        report,
      };
    } catch (error) {
      console.error('Error processing PDF:', error);
      throw new Error(`Failed to process PDF: ${error.message}`);
    } finally {
      // 5. Cleanup the whole per-upload dir (PDF, JSON, report, images)
      await fs.rm(uploadDir, { recursive: true, force: true }).catch(() => {});
    }
  }

  /**
   * Resolve the Python executable:
   * 1. PYTHON_EXE env var (explicit override, works in Docker)
   * 2. bundled venv (dev machines)
   * 3. `python` on PATH
   */
  private resolvePythonExecutable(): string {
    if (process.env.PYTHON_EXE) {
      return process.env.PYTHON_EXE;
    }
    const venvPython = path.join(
      process.cwd(),
      'venv',
      'Scripts',
      'python.exe',
    );
    try {
      if (existsSync(venvPython)) {
        return venvPython;
      }
    } catch {
      // fall through
    }
    return 'python';
  }

  private async uploadImageToSupabase(localPath: string): Promise<string> {
    const fileContent = await fs.readFile(localPath);
    const ext = path.extname(localPath).toLowerCase();
    const contentType = IMAGE_MIME_TYPES[ext] || 'application/octet-stream';
    const fileName = `questions/${Date.now()}_${path.basename(localPath)}`;

    const { data, error } = await this.supabase.storage
      .from('images')
      .upload(fileName, fileContent, {
        contentType,
        upsert: false,
      });

    if (error) throw error;

    const {
      data: { publicUrl },
    } = this.supabase.storage.from('images').getPublicUrl(fileName);

    return publicUrl;
  }

  async findAll() {
    return await this.db.select().from(questions);
  }

  async findByCategory(category: string) {
    return await this.db
      .select()
      .from(questions)
      .where(eq(questions.category, category));
  }
}
