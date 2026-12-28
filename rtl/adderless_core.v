// Adderless CPU core (issue #66), written from DR-0001 to DR-0004.
//
// No adder (DR-0001): there is no word-level add, subtract or magnitude
// operator anywhere in this file, and tools/check_rtl.py fails if one
// appears. The four places that would normally want one:
//
//   PC step, INC   bit i toggles when every lower bit is one
//                  (prefix all-ones terms)
//   DEC            bit i toggles when every lower bit is zero
//                  (prefix all-zeros terms)
//   stack index    the same two prefix structures, three bits wide
//   CMP            equality from an XNOR reduction; less-than from the
//                  highest differing bit, chosen by a priority chain
//
// One state per instruction cycle. `retire` marks the closing edge of an
// instruction; that is the only place an interrupt is accepted (DR-0004).
//
// ADDERLESS_MUTATE (set only through request options.source_defines by
// tools/cpu.py --control) compiles a mutant whose taken conditional
// branch is one cycle short. It is the suite's negative control.

`timescale 1ns/1ps
`default_nettype none

module adderless_core (
    input  wire        clk,
    input  wire        rst_n,
    output wire [10:0] prog_addr,
    input  wire [7:0]  prog_data,
    output wire [7:0]  strobe,
    output wire [7:0]  select,
    input  wire [7:0]  data_i,
    output wire [7:0]  data_o,
    output wire        data_oe,
    input  wire        irq,
    output wire        ack,
    output wire        halt
);

    // ------------------------------------------------------------------
    // Cycle states. The testbench reads these numbers
    // (verification/cpu_bench.py); keep the two lists together.
    // ------------------------------------------------------------------
    localparam [3:0] S_FETCH = 4'd0;   // cycle 1: consume the opcode
    localparam [3:0] S_OPND  = 4'd1;   // cycle 2: consume the second byte
    localparam [3:0] S_JUMP  = 4'd2;   // cycle 3: taken branch or CALL
    localparam [3:0] S_OUT   = 4'd3;   // OUT cycle 2: drive the bus
    localparam [3:0] S_IN    = 4'd4;   // IN cycle 2: capture the bus
    localparam [3:0] S_RET   = 4'd5;   // RET cycle 2: pop and redirect
    localparam [3:0] S_REI2  = 4'd6;   // REI cycle 2: pop into target
    localparam [3:0] S_REI3  = 4'd7;   // REI cycle 3: redirect, restore
    localparam [3:0] S_WAIT  = 4'd8;   // WAI, waiting at the boundary
    localparam [3:0] S_ACK   = 4'd9;   // interrupt acknowledge
    localparam [3:0] S_VEC   = 4'd10;  // load PC from the vector
    localparam [3:0] S_HALT  = 4'd11;  // reserved opcode; reset only

    // Architectural state (DR-0002).
    reg [10:0] pc;
    reg [7:0]  a;
    reg [7:0]  r0, r1, r2, r3, r4, r5, r6;  // no reset (DR-0002)
    reg        z, c, ie;
    reg [10:0] stack [0:7];                 // contents have no reset
    reg [7:0]  valid;                       // one valid bit per entry
    reg [2:0]  sp;                          // next entry to push, circular

    // Interrupt state (DR-0004).
    reg        saved_z, saved_c;
    reg        irq_s1, irq_s2;              // two-stage synchronizer

    // Sequencing state.
    reg [3:0]  state;
    reg [7:0]  ir;                          // latched opcode
    reg [7:0]  port_oh;                     // latched one-hot port field
    reg [10:0] target;                      // captured redirect address

    // ------------------------------------------------------------------
    // PC step: toggle bit i when bits below i are all ones. Wraps from
    // 0x7FF to 0x000 because bit 10 has nothing above it to carry into.
    // ------------------------------------------------------------------
    wire [10:0] pc_toggle = {&pc[9:0], &pc[8:0], &pc[7:0], &pc[6:0],
                             &pc[5:0], &pc[4:0], &pc[3:0], &pc[2:0],
                             &pc[1:0], pc[0], 1'b1};
    wire [10:0] pc_step = pc ^ pc_toggle;

    // ------------------------------------------------------------------
    // Register read port. The field is always prog_data[2:0]: the MOV
    // source and the ALU operand of the opcode being fetched.
    // ------------------------------------------------------------------
    reg [7:0] rs;
    always @* begin
        case (prog_data[2:0])
            3'd0:    rs = a;
            3'd1:    rs = r0;
            3'd2:    rs = r1;
            3'd3:    rs = r2;
            3'd4:    rs = r3;
            3'd5:    rs = r4;
            3'd6:    rs = r5;
            default: rs = r6;
        endcase
    end

    // ------------------------------------------------------------------
    // INC: toggle bit i when the lower bits are all ones.
    // DEC: toggle bit i when the lower bits are all zeros.
    // Carry and borrow out are "operand was 0xFF" and "was 0x00".
    // ------------------------------------------------------------------
    wire [7:0] inc_toggle = {&rs[6:0], &rs[5:0], &rs[4:0], &rs[3:0],
                             &rs[2:0], &rs[1:0], rs[0], 1'b1};
    wire [7:0] dec_toggle = {~|rs[6:0], ~|rs[5:0], ~|rs[4:0], ~|rs[3:0],
                             ~|rs[2:0], ~|rs[1:0], ~rs[0], 1'b1};
    wire [7:0] inc_result = rs ^ inc_toggle;
    wire [7:0] dec_result = rs ^ dec_toggle;

    // ------------------------------------------------------------------
    // CMP A,r: no difference word. `diff` marks unequal bits; A < r when
    // the highest unequal bit is set in r. same_above[i] is "every bit
    // above i is equal", so at most one term of the OR can be live.
    // ------------------------------------------------------------------
    wire [7:0] diff = a ^ rs;
    wire [7:0] same_above = {1'b1,        ~diff[7],    ~|diff[7:6],
                             ~|diff[7:5], ~|diff[7:4], ~|diff[7:3],
                             ~|diff[7:2], ~|diff[7:1]};
    wire cmp_eq = ~|diff;
    wire cmp_lt = |(same_above & diff & rs);

    // ------------------------------------------------------------------
    // Return stack index (circular, so overflow overwrites the oldest)
    // and the pop value (0x000 when the top entry is invalid: the valid
    // entries are contiguous below sp, so that means the stack is empty).
    // ------------------------------------------------------------------
    wire [2:0] sp_up   = sp ^ {&sp[1:0],  sp[0], 1'b1};
    wire [2:0] sp_down = sp ^ {~|sp[1:0], ~sp[0], 1'b1};
    // The valid bits are updated through one-hot masks: a variable-index
    // bit write makes synthesis build the bit offset arithmetically.
    wire [7:0] push_mask = 8'h01 << sp;
    wire [7:0] top_mask  = 8'h01 << sp_down;
    wire       top_valid = |(valid & top_mask);
    wire [10:0] pop_addr = top_valid ? stack[sp_down] : 11'h000;

    // ------------------------------------------------------------------
    // Decode of the opcode being fetched.
    // ------------------------------------------------------------------
    wire is_reserved =
        (prog_data[7:6] == 2'b10 && prog_data[5] &&
                                    (prog_data[4] | prog_data[3])) // 101,11x
        || (prog_data[7:4] == 4'hC && prog_data[0])                // 1100rrr1
        || (prog_data[7:4] == 4'hE && (prog_data[3] ||
                                       &prog_data[2:1]))           // E6..EF
        || (prog_data[7:3] == 5'b11111);                           // F8..FF
    wire is_in = prog_data[7:3] == 5'b11011;
    wire [7:0] decoded_port = 8'h01 << prog_data[2:0];

    // Branch condition of the latched opcode (reserved values never
    // reach S_OPND).
    reg taken;
    always @* begin
        case (ir[5:3])
            3'b000:  taken = 1'b1;   // JMP
            3'b001:  taken = z;      // JZ
            3'b010:  taken = ~z;     // JNZ
            3'b011:  taken = c;      // JC
            default: taken = ~c;     // JNC
        endcase
    end

    // ------------------------------------------------------------------
    // Next state.
    // ------------------------------------------------------------------
    reg [3:0]  state_d;
    reg [10:0] pc_d, target_d;
    reg [7:0]  ir_d, port_d;
    reg        z_d, c_d, ie_d, saved_z_d, saved_c_d;
    reg        we;          // register file write
    reg [2:0]  waddr;       // 000 = A
    reg [7:0]  wdata;
    reg        push, pop;
    reg        retire;

    always @* begin
        state_d   = state;
        pc_d      = pc;
        target_d  = target;
        ir_d      = ir;
        port_d    = port_oh;
        z_d       = z;
        c_d       = c;
        ie_d      = ie;
        saved_z_d = saved_z;
        saved_c_d = saved_c;
        we        = 1'b0;
        waddr     = 3'd0;
        wdata     = 8'h00;
        push      = 1'b0;
        pop       = 1'b0;
        retire    = 1'b0;

        case (state)
            S_FETCH: begin
                ir_d   = prog_data;
                port_d = decoded_port;
                pc_d   = pc_step;
                if (is_reserved) begin
                    // Halt wins over an eligible IRQ: no retire.
                    state_d = S_HALT;
                end else begin
                    case (prog_data[7:6])
                        2'b00: begin                     // MOV dst,src
                            we     = 1'b1;
                            waddr  = prog_data[5:3];
                            wdata  = rs;
                            retire = 1'b1;
                        end
                        2'b01: begin
                            retire = 1'b1;
                            case (prog_data[5:3])
                                3'b000: begin            // INC r
                                    we    = 1'b1;
                                    waddr = prog_data[2:0];
                                    wdata = inc_result;
                                    c_d   = &rs;
                                    z_d   = ~|inc_result;
                                end
                                3'b001: begin            // DEC r
                                    we    = 1'b1;
                                    waddr = prog_data[2:0];
                                    wdata = dec_result;
                                    c_d   = ~|rs;
                                    z_d   = ~|dec_result;
                                end
                                3'b010: begin            // AND A,r
                                    we    = 1'b1;
                                    wdata = a & rs;
                                    z_d   = ~|(a & rs);
                                end
                                3'b011: begin            // OR A,r
                                    we    = 1'b1;
                                    wdata = a | rs;
                                    z_d   = ~|(a | rs);
                                end
                                3'b100: begin            // XOR A,r
                                    we    = 1'b1;
                                    wdata = a ^ rs;
                                    z_d   = ~|(a ^ rs);
                                end
                                3'b101: begin            // CMP A,r
                                    z_d = cmp_eq;
                                    c_d = cmp_lt;
                                end
                                3'b110: begin            // SHL
                                    we    = 1'b1;
                                    wdata = {a[6:0], 1'b0};
                                    c_d   = a[7];
                                    z_d   = ~|a[6:0];
                                end
                                default: begin           // SHR
                                    we    = 1'b1;
                                    wdata = {1'b0, a[7:1]};
                                    c_d   = a[0];
                                    z_d   = ~|a[7:1];
                                end
                            endcase
                        end
                        2'b10: state_d = S_OPND;         // branch
                        default: begin
                            case (prog_data[5:4])
                                2'b00: state_d = S_OPND; // MOV r,#imm8
                                2'b01: state_d = is_in ? S_IN : S_OUT;
                                2'b10: begin
                                    case (prog_data[3:0])
                                        4'h0: state_d = S_RET;
                                        4'h1: state_d = S_REI2;
                                        4'h2: begin      // WAI
                                            state_d = S_WAIT;
                                            retire  = 1'b1;
                                        end
                                        4'h4: begin      // CLC
                                            c_d    = 1'b0;
                                            retire = 1'b1;
                                        end
                                        4'h5: begin      // STC
                                            c_d    = 1'b1;
                                            retire = 1'b1;
                                        end
                                        default: retire = 1'b1;  // NOP
                                    endcase
                                end
                                default: state_d = S_OPND;       // CALL
                            endcase
                        end
                    endcase
                end
            end

            S_OPND: begin
                pc_d     = pc_step;
                target_d = {ir[2:0], prog_data};
                if (ir[7:4] == 4'hC) begin               // MOV r,#imm8
                    we     = 1'b1;
                    waddr  = ir[3:1];
                    wdata  = prog_data;
                    z_d    = ~|prog_data;
                    retire = 1'b1;
                end else if (ir[7]  && ir[6]) begin      // CALL
                    state_d = S_JUMP;
                end else if (ir[5:3] == 3'b000) begin    // JMP
                    pc_d   = {ir[2:0], prog_data};
                    retire = 1'b1;
                end else if (taken) begin
`ifdef ADDERLESS_MUTATE
                    pc_d   = {ir[2:0], prog_data};
                    retire = 1'b1;
`else
                    state_d = S_JUMP;
`endif
                end else begin
                    retire = 1'b1;
                end
            end

            S_JUMP: begin
                push   = ir[6];                          // CALL only
                pc_d   = target;
                retire = 1'b1;
            end

            S_OUT: retire = 1'b1;

            S_IN: begin
                we     = 1'b1;
                wdata  = data_i;
                z_d    = ~|data_i;
                retire = 1'b1;
            end

            S_RET: begin
                pop    = 1'b1;
                pc_d   = pop_addr;
                retire = 1'b1;
            end

            S_REI2: begin
                pop      = 1'b1;
                target_d = pop_addr;
                state_d  = S_REI3;
            end

            S_REI3: begin
                pc_d   = target;
                z_d    = saved_z;
                c_d    = saved_c;
                ie_d   = 1'b1;
                retire = 1'b1;
            end

            S_WAIT: retire = 1'b1;

            S_ACK: begin
                push     = 1'b1;                         // next unexecuted PC
                target_d = {3'b111, data_i};             // page 7, no offset sum
                state_d  = S_VEC;
            end

            S_VEC: begin
                pc_d    = target;
                state_d = S_FETCH;
            end

            default: state_d = S_HALT;                   // S_HALT
        endcase

        // Instruction boundary: acceptance uses the retiring
        // instruction's resulting Z, C and IE (DR-0004).
        if (retire) begin
            if (irq_s2 && ie_d) begin
                state_d   = S_ACK;
                saved_z_d = z_d;
                saved_c_d = c_d;
                ie_d      = 1'b0;
            end else if (state != S_WAIT && state_d != S_WAIT) begin
                state_d = S_FETCH;
            end
        end
    end

    // ------------------------------------------------------------------
    // Registers with reset.
    // ------------------------------------------------------------------
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state   <= S_FETCH;
            pc      <= 11'h000;
            a       <= 8'h00;
            z       <= 1'b0;
            c       <= 1'b0;
            ie      <= 1'b0;
            saved_z <= 1'b0;
            saved_c <= 1'b0;
            irq_s1  <= 1'b0;
            irq_s2  <= 1'b0;
            ir      <= 8'h00;
            port_oh <= 8'h00;
            target  <= 11'h000;
            sp      <= 3'd0;
            valid   <= 8'h00;
        end else begin
            state   <= state_d;
            pc      <= pc_d;
            z       <= z_d;
            c       <= c_d;
            ie      <= ie_d;
            saved_z <= saved_z_d;
            saved_c <= saved_c_d;
            irq_s1  <= irq;
            irq_s2  <= irq_s1;
            ir      <= ir_d;
            port_oh <= port_d;
            target  <= target_d;
            if (we && waddr == 3'd0) a <= wdata;
            if (push) begin
                valid <= valid | push_mask;
                sp    <= sp_up;
            end else if (pop && top_valid) begin
                valid <= valid & ~top_mask;
                sp    <= sp_down;
            end
        end
    end

    // Registers without reset (DR-0002). rst_n only blocks writes while
    // reset is held.
    always @(posedge clk) begin
        if (rst_n && push) stack[sp] <= pc;
        if (rst_n && we) begin
            case (waddr)
                3'd1: r0 <= wdata;
                3'd2: r1 <= wdata;
                3'd3: r2 <= wdata;
                3'd4: r3 <= wdata;
                3'd5: r4 <= wdata;
                3'd6: r5 <= wdata;
                3'd7: r6 <= wdata;
                default: ;          // A is written above
            endcase
        end
    end

    // ------------------------------------------------------------------
    // DR-0003 select. The latch closes at the fetch edge and holds the
    // already driven one-hot value while the ROM address and state change.
    // When it next opens, the registered IN port presents the same value.
    wire sel_fetch = state == S_FETCH && is_in;
    wire sel_in = state == S_IN;
    wire [7:0] select_d = ({8{rst_n && sel_fetch}} & decoded_port) |
                          ({8{rst_n && sel_in}} & port_oh);
    wire select_open = !clk || !rst_n;
    reg [7:0] select_latched;
    always @* begin
        if (select_open) select_latched = select_d;
    end

    // At IN retirement the ROM has had the entire transfer cycle to
    // settle at the next address. Drop a departing port during the high
    // half-cycle, before the latch can present a different port. A repeated
    // port stays enabled throughout. An accepted interrupt ends the read.
    reg [7:0] select_keep;
    wire next_is_in = is_in && !(irq_s2 && ie);
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) select_keep <= 8'hff;
        else if (sel_in)
            select_keep <= ~port_oh | ({8{next_is_in}} & decoded_port);
        else select_keep <= 8'hff;
    end

    assign prog_addr = pc;
    assign select    = {8{rst_n}} & select_keep & select_latched;
    // A register boundary keeps the live ROM decode out of OUT strobe's
    // zero-budget combinational path (DR-0006).
    assign strobe    = state == S_OUT ? port_oh : 8'h00;
    assign data_o    = a;
    assign data_oe   = state == S_OUT;
    assign ack       = state == S_ACK;
    assign halt      = state == S_HALT;

endmodule

`default_nettype wire
