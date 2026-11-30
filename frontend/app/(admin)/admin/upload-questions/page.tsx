"use client";

import { useState, useCallback } from "react";
import {
  Container,
  Stack,
  Title,
  Paper,
  FileInput,
  Text,
  Loader,
  Alert,
} from "@mantine/core";
import { modals } from "@mantine/modals";
import {
  IconUpload,
  IconAlertCircle,
  IconCheck,
} from "@tabler/icons-react";
import { apiClient, getApiErrorMessage } from "@/lib/axios";
import { AppButton } from "@/components/AppButton";
import { QuestionsTable } from "@/components/QuestionsTable";
import type { Question } from "@/lib/validation";

type EditableFields = {
  correct_answer: string;
  category: string;
};

interface ExtractionReport {
  total_pages: number;
  unknown_pages: number[];
  questions_extracted: number;
  questions_flagged: number;
  flagged_indices: number[];
  flag_types_present: string[];
}

interface UploadResponse {
  success: boolean;
  count: number;
  questions: Question[];
  report?: ExtractionReport;
}

export default function UploadQuestionsPage() {
  const [file, setFile] = useState<File | null>(null);
  const [loading, setLoading] = useState(false);
  const [questions, setQuestions] = useState<Question[]>([]);
  const [editableFields, setEditableFields] = useState<Record<number, EditableFields>>({});
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<ExtractionReport | null>(null);
  const [planLevel, setPlanLevel] = useState<string | null>("Intermediate");
  const [saveSuccess, setSaveSuccess] = useState(false);

  const handleUpload = async () => {
    if (!file) return;

    setLoading(true);
    setError(null);
    setEditableFields({});
    setReport(null);

    try {
      const formData = new FormData();
      formData.append("file", file);

      const response = await apiClient.post<UploadResponse>(
        "/questions/upload-pdf",
        formData,
        {
          headers: {
            "Content-Type": "multipart/form-data",
          },
        },
      );

      if (response.data.success) {
        setQuestions(response.data.questions);
        setReport(response.data.report || null);
        console.log(`Extracted ${response.data.count} questions`);
      }
    } catch (err) {
      console.error("Upload error:", err);
      setError(getApiErrorMessage(err, "Failed to upload PDF"));
    } finally {
      setLoading(false);
    }
  };

  const handleCorrectAnswerChange = useCallback(
    (index: number, value: string | null) => {
      setEditableFields((prev) => ({
        ...prev,
        [index]: {
          ...prev[index],
          correct_answer: value || "",
        },
      }));
    },
    [],
  );

  const handleCategoryChange = useCallback(
    (index: number, value: string | null) => {
      setEditableFields((prev) => ({
        ...prev,
        [index]: {
          ...prev[index],
          category: value || "",
        },
      }));
    },
    [],
  );

  const handleDeleteQuestion = useCallback((index: number) => {
    setQuestions((prev) => prev.filter((_, i) => i !== index));
    setEditableFields((prev) => {
      const next: typeof prev = {};
      for (const [key, value] of Object.entries(prev)) {
        const idx = Number(key);
        if (idx === index) continue;
        next[idx > index ? idx - 1 : idx] = value;
      }
      return next;
    });
  }, []);

  const handleSave = () => {
    const flaggedCount = questions.filter((q) => (q.flags?.length ?? 0) > 0).length;

    if (flaggedCount > 0) {
      modals.openConfirmModal({
        title: "Flagged questions",
        children: (
          <Text size="sm">
            {flaggedCount} question(s) still have extraction warnings (e.g.
            missing answer or unrecognized category). Saving will store them as-is.
            Are you sure?
          </Text>
        ),
        labels: { confirm: "Save anyway", cancel: "Keep reviewing" },
        confirmProps: { color: "red" },
        onConfirm: () => void saveQuestions(),
      });
      return;
    }
    void saveQuestions();
  };

  const saveQuestions = async () => {
    if (!planLevel) return;

    setLoading(true);
    setError(null);

    try {
      const questionsToSave = questions.map((q, index) => {
        const edited = editableFields[index];
        return {
          questionText: q.question_text,
          questionType: "radiogroup",
          choices: q.choices,
          correctAnswer: edited?.correct_answer ?? q.correct_answer,
          category: edited?.category ?? q.category,
          planLevel: planLevel,
          explanation: q.explanation || "",
          imageUrl: q.image_url || undefined,
          explanationImageUrl: q.explanation_image_url || undefined,
        };
      });

      await apiClient.post("/questions/bulk", { questions: questionsToSave });

      setSaveSuccess(true);
      setQuestions([]);
      setEditableFields({});
      setReport(null);
      setFile(null);
      setPlanLevel("Primary");

      setTimeout(() => setSaveSuccess(false), 5000);
    } catch (err) {
      console.error("Save error:", err);
      setError(getApiErrorMessage(err, "Failed to save questions"));
    } finally {
      setLoading(false);
    }
  };

  return (
    <Container size="xl" py="xl">
      <Stack gap="lg">
        <Title order={2}>Upload Questions from PDF</Title>

        <Paper p="md" withBorder>
          <Stack gap="md">
            <FileInput
              label="Select PDF File"
              placeholder="Choose a PDF file"
              accept="application/pdf"
              value={file}
              onChange={setFile}
              leftSection={<IconUpload size={16} />}
              disabled={loading}
            />

            <AppButton
              onClick={handleUpload}
              disabled={!file || loading}
              appVariant="admin"
              leftSection={
                loading ? <Loader size="xs" color="dark" /> : <IconUpload size={16} />
              }
            >
              {loading ? "Uploading..." : "Upload and Extract Questions"}
            </AppButton>

            {file && (
              <Text size="sm" c="dimmed">
                Selected: {file.name} ({(file.size / 1024).toFixed(2)} KB)
              </Text>
            )}

            {error && (
              <Alert icon={<IconAlertCircle size={16} />} title="Error" color="red">
                {error}
              </Alert>
            )}

            {saveSuccess && (
              <Alert icon={<IconCheck size={16} />} title="Success" color="green">
                Successfully saved questions to database!
              </Alert>
            )}

            {questions.length > 0 && (
              <Alert icon={<IconAlertCircle size={16} />} title="Success" color="green">
                Successfully extracted {questions.length} questions!
              </Alert>
            )}

            {report && report.unknown_pages.length > 0 && (
              <Alert
                icon={<IconAlertCircle size={16} />}
                title="Extraction warnings"
                color="yellow"
              >
                {report.unknown_pages.length} page(s) could not be classified and
                were skipped (pages {report.unknown_pages.join(", ")}). Check that
                no questions are missing before saving.
              </Alert>
            )}
          </Stack>
        </Paper>

        {questions.length > 0 && (
          <QuestionsTable
            questions={questions}
            editableFields={editableFields}
            planLevel={planLevel || ""}
            onCorrectAnswerChange={handleCorrectAnswerChange}
            onCategoryChange={handleCategoryChange}
            onPlanLevelChange={setPlanLevel}
            onDelete={handleDeleteQuestion}
            onSave={handleSave}
            canSave={true}
            saving={loading}
          />
        )}
      </Stack>
    </Container>
  );
}