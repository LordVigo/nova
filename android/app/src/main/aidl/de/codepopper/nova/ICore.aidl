package de.codepopper.nova;

/** Einzige Bruecke zwischen der Ansicht (:ui) und dem Kern. */
interface ICore {
    /** Der gekoppelte Laptop als JSON. Leer: nicht gekoppelt. Eine Methode statt vier, damit Adresse, Schluessel und Fingerabdruck immer zusammenpassen. */
    String laptop();

    /** Startet den Dienst, falls er nicht laeuft, und laesst ihn nach der Verbindung sehen. */
    oneway void wake();

    /** Was dem Handy seit der Einrichtung abhandenkam, als Satz fuer oben in der App. Leer: nichts. */
    String hint();
}
