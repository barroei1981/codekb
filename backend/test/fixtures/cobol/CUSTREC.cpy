      * Customer record.
       01  CUSTOMER-RECORD.
           05  CUST-ID            PIC 9(8).
           05  CUST-NAME.
               10  CUST-FIRST     PIC X(20).
               10  CUST-LAST      PIC X(20).
           05  CUST-STATUS        PIC X.
               88  CUST-ACTIVE    VALUE 'A'.
           05  CUST-BALANCES      OCCURS 12 TIMES PIC S9(7)V99.
           05  CUST-ID-ALPHA      REDEFINES CUST-STATUS PIC X.
           05  FILLER             PIC X(4).
           05  FILLER             PIC X(2).
       66  CUST-KEY RENAMES CUST-ID.
       77  CUST-COUNT             PIC 9(4).
