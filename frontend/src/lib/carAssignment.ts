/**
 * Car assignment — whether the driver has an active rental (car_rentals status = 1).
 */

export interface CarAssignmentInfo {
  assigned: boolean
  label: string
  description: string
  badgeClass: string
  titleClass: string
}

export function classifyCarAssignment(hasCarAssigned: boolean | null | undefined): CarAssignmentInfo {
  if (hasCarAssigned) {
    return {
      assigned: true,
      label: 'Carro asignado',
      description: 'Tiene un carro activo (status 1) y puede trabajar.',
      badgeClass: 'bg-emerald-500/20 text-emerald-400',
      titleClass: 'text-emerald-400',
    }
  }

  return {
    assigned: false,
    label: 'Sin carro',
    description: 'No tiene carro asignado activo. La predicción se mantiene en 0 hasta recuperarlo.',
    badgeClass: 'bg-red-500/20 text-red-400',
    titleClass: 'text-red-400',
  }
}
