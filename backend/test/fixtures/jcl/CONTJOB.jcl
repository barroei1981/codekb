//CONTJOB  JOB (ACCT),
//* a comment between continuation lines
//             'CONTINUED',
//             CLASS=A
//STEP1    EXEC PGM=PAYCALC,
//             PARM='YEAR END RUN FOR ALL THE PAYROLL GRADES AND THE
//             CONTRACTORS'
//OUTDD    DD DSN=PAY.YEAR,
//             DISP=(NEW,CATLG)
