// Testbench wrapper for the CPU (issue #66): a combinational ROM and the
// external drivers on the shared bus. verification/cpu_bench.py drives the
// clock, reset, irq and every external driver.
//
// drv_en collects each driver's own enable (DR-0003, "Bus ownership and
// timing"): bit 0 the CPU, bits 8:1 the peripherals on ports 7:0, bit 9
// the interrupt controller, bit 10 a spare driver that exists only for the
// bus monitor's negative control.

`timescale 1ns/1ps

module tb_cpu;

    reg         clk;
    reg         rst_n;
    reg         irq;
    wire [10:0] prog_addr;
    wire [7:0]  prog_data;
    wire [7:0]  strobe;
    wire [7:0]  select;
    wire [7:0]  data;
    wire        ack;
    wire        halt;

    reg [7:0] rom [0:2047];
    assign prog_data = rom[prog_addr];

    reg [7:0]  per_oe;
    reg [63:0] per_do;
    reg        irqc_oe;
    reg [7:0]  irqc_do;
    reg        spare_oe;
    reg [7:0]  spare_do;

    genvar p;
    generate
        for (p = 0; p < 8; p = p + 1) begin : g_per
            assign data = per_oe[p] ? per_do[8 * p +: 8] : 8'bzzzzzzzz;
        end
    endgenerate
    assign data = irqc_oe  ? irqc_do  : 8'bzzzzzzzz;
    assign data = spare_oe ? spare_do : 8'bzzzzzzzz;

    adderless_cpu u_cpu (
        .clk       (clk),
        .rst_n     (rst_n),
        .prog_addr (prog_addr),
        .prog_data (prog_data),
        .strobe    (strobe),
        .select    (select),
        .data      (data),
        .irq       (irq),
        .ack       (ack),
        .halt      (halt)
    );

    wire [10:0] drv_en = {spare_oe, irqc_oe, per_oe, u_cpu.u_core.data_oe};

endmodule
