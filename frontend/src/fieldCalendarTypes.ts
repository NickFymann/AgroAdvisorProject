import type { Point } from './types';

export type Field = {
  id: string;
  name: string;
  point: Point;
  plantings: Planting[];
};

export type Planting = {
  id: string;
  field_id: string;
  crop_id: string;
  crop_name: string;
  crop_form: string | null;
  harvest_year: number;
  planned_sowing_date: string | null;
  sown_date: string | null;
  stage: string | null;
  finished: boolean;
};

export type PlantingUpdate = Partial<Pick<Planting, 'planned_sowing_date' | 'sown_date' | 'stage' | 'finished'>>;

export type FieldTask = { id: string; title: string; due_date: string; completed: boolean };
export type FieldNote = { id: string; text: string; created_at: string };
export type FieldMessage = { id: string; role: 'user' | 'assistant'; text: string; created_at: string };

export type PlantingDetail = {
  field: Field;
  planting: Planting;
  tasks: FieldTask[];
  notes: FieldNote[];
  messages: FieldMessage[];
  planned_weeks: string[];
};

export type PlantingAssessment = {
  status: 'suitable' | 'limited' | 'unsuitable' | 'insufficient';
  summary: string;
  sowing_month: number | null;
  sowing_year: number | null;
};
