# Simple code patch v1 invalid fixture

Actual recipe model reported 160/160 dev, 12/12 screen, 563/563 heldout. Before functional diff qualification, inspection found missing math import in rounding fixtures. No real patch qualification claimed; complete original source, predictions and checkpoint preserved. V2 re-freezes source with valid import and distinct seeds, preflights original behavior and actually applies/grades every generated patch.
